import re
import json
import os
import time
import hashlib
import unicodedata
from datetime import datetime
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import cv2
import fitz
import numpy as np
import pytesseract
import utils.tesseract_config  # noqa: F401
from rapidfuzz import fuzz

from utils.ocr_doctr import doctr_disponivel, executar_doctr_imagem
from utils.ocr_easy import easyocr_disponivel, executar_easyocr_imagem
from utils.htr_handwriting import (
    construir_nome_consenso_cartao_ponto as construir_nome_consenso_cartao_ponto_htr,
    executar_htr_local_imagem,
    extrair_nome_htr_cartao_ponto,
    htr_modelo_info,
)
from utils.ocr_paddle import executar_paddleocr_imagem, executar_paddleocr_regiao, paddle_disponivel
from utils.ocr_paddle_vl import executar_paddle_vl_imagem, paddle_vl_habilitado
from utils.ocr_surya import executar_surya_ocr_imagem, surya_disponivel
from utils.signature_detection import pontuar_rubrica
from utils.yolo_signature_detection import caminhos_modelos_yolo
from services.cartao_ponto_image_analyzer import analisar_marcacoes_por_celulas
from services.cartao_ponto_adaptive import analisar_marcacoes_adaptativas
from services.cartao_ponto_modelos import identificar_modelo_cartao_ponto


FECHAMENTO_TOKENS = [
    "ASSINATURA DO EMPREGADO",
    "ASSINATURA",
    "RUBRICA",
    "RECEBI O SALDO",
    "RECONHECO A EXATIDAO",
    "2 QUINZENA",
    "2A QUINZENA",
]

PALAVRAS_CHAVE_CARTAO = [
    "NOME", "COLABORADOR", "FUNCIONARIO", "FUNCIONÁRIO", "EMPREGADO",
    "FOLHA DE PONTO", "PERIODO", "PERÍODO", "ENTRADA", "SAIDA", "SAÍDA",
    "ASSINATURA", "LOG DE ASSINATURA", "ASSINADO EM",
]

RECORTE_CFG = {
    "topo": (0.0, 0.0, 1.0, 0.35),
    # Campo manuscrito do empregado nos cartões manuais girados.
    # Linha manuscrita do empregado. O recorte antigo tinha somente 3,5% da
    # altura da página e cortava os ascendentes/descendentes das letras.
    "nome_htr": (0.50, 0.13, 0.98, 0.225),
    # Alguns layouts posicionam o campo do empregado à esquerda; outros, à
    # direita. Mantemos as três leituras para escolher a que contém a âncora.
    "faixa_nome": (0.0, 0.06, 1.0, 0.38),
    "faixa_nome_esquerda": (0.0, 0.06, 0.60, 0.38),
    "faixa_nome_direita": (0.40, 0.06, 1.0, 0.38),
    "cabecalho_esquerdo": (0.0, 0.0, 0.70, 0.30),
    "cabecalho_direito": (0.60, 0.0, 1.0, 0.30),
    "tabela": (0.0, 0.20, 1.0, 0.85),
    "coluna_assinatura": (0.70, 0.20, 1.0, 0.90),
    "rodape": (0.0, 0.75, 1.0, 1.0),
}

_YOLO_MODELS = None
CACHE_VERSION = "v30_adaptive_regions_variable_cells_base_htr_vl_perf"


def _cache_dir():
    pasta = os.path.join(".cache", "cartao_ponto")
    os.makedirs(pasta, exist_ok=True)
    return pasta


def _cache_key(caminho_arquivo, pagina, dpi=200, tipo_recorte="pagina"):
    st = os.stat(caminho_arquivo)
    bruto = f"{CACHE_VERSION}|{os.path.abspath(caminho_arquivo)}|{pagina}|{st.st_size}|{st.st_mtime_ns}|{dpi}|{tipo_recorte}"
    return hashlib.sha256(bruto.encode("utf-8")).hexdigest()


def _cache_load(chave, sufixo):
    path = os.path.join(_cache_dir(), f"{chave}_{sufixo}.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _cache_save(chave, sufixo, payload):
    path = os.path.join(_cache_dir(), f"{chave}_{sufixo}.json")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except Exception:
        pass


def _bool_env(nome, default=False):
    valor = str(os.getenv(nome, "")).strip().lower()
    if not valor:
        return default
    return valor in {"1", "true", "yes", "on", "sim", "enabled"}


def _nome_chave(texto):
    txt = unicodedata.normalize("NFKD", str(texto or ""))
    txt = "".join(c for c in txt if not unicodedata.combining(c))
    txt = re.sub(r"\s+", " ", txt).strip().lower()
    return txt


def _nome_valido_local(nome):
    nome = str(nome or "").strip()
    if not nome:
        return False
    if re.search(r"\d", nome):
        return False
    partes = [p for p in re.split(r"\s+", nome) if p]
    if len(partes) < 2 or len(partes) > 6:
        return False
    # Evita aceitar artefatos de OCR como nome quando uma letra domina quase
    # todo o token (ex.: "WwW OOOOOWLN Ss").
    for parte in partes:
        letras = re.sub(r"[^A-Za-zÀ-Úà-ú]", "", parte).upper()
        if len(letras) >= 4 and max(Counter(letras).values()) / len(letras) > 0.60:
            return False
    up = nome.upper()
    bloqueios = [
        "EMPREGADOR", "RAZAO", "SOCIAL", "ASSINATURA", "QUINZENA", "HORARIO",
        "JORNADA", "CNPJ", "CPF", "CTPS", "LTDA", "EIRELI", "EPP", "S/A",
        "FOLHA", "PONTO", "HORAS", "TOTAL", "SEMANAL", "POINT", "THERMIC",
        "CONSTRUCOES", "EMPREEND", "ENGENHARIA", "COMERCIO", "SERVICOS", "INDUSTRIA", "SPE",
        "FUNCIONARIO", "FUNCIONARIO",
    ]
    if any(b in up for b in bloqueios):
        return False
    return True


def _score_similaridade_nome(a, b):
    a_n = _nome_chave(a)
    b_n = _nome_chave(b)
    if not a_n or not b_n:
        return 0.0
    return max(fuzz.token_sort_ratio(a_n, b_n), fuzz.partial_ratio(a_n, b_n)) / 100.0


def _texto_para_nome_info(texto, nomes_esperados=None):
    info = extrair_nome_cartao_ponto_info(texto or "", nomes_esperados=nomes_esperados)
    nome = str(info.get("nome") or "").strip()
    if not nome:
        return {"nome": "", "nome_encontrado": False, "confianca": 0.0, "origem": "nao_encontrado"}
    return {
        "nome": nome,
        "nome_encontrado": True,
        "confianca": float(info.get("confianca") or 0.0),
        "origem": str(info.get("origem") or "ocr"),
        "ancora": str(info.get("ancora_usada") or info.get("ancora") or ""),
    }


def _escolher_recorte_nome(recortes):
    for chave in ("nome_htr", "faixa_nome_direita", "faixa_nome_esquerda", "faixa_nome", "cabecalho_direito", "cabecalho_esquerdo", "topo", "pagina_inteira_recortada"):
        img = (recortes or {}).get(chave)
        if img is not None and getattr(img, "size", 0) > 0:
            return img
    return None


def construir_nome_consenso_cartao_ponto(
    nome_base="",
    nome_tesseract="",
    nome_paddle="",
    nome_htr="",
    nomes_esperados=None,
):
    return construir_nome_consenso_cartao_ponto_htr(
        nome_base=nome_base,
        nome_tesseract=nome_tesseract,
        nome_paddle=nome_paddle,
        nome_htr=nome_htr,
        nomes_esperados=nomes_esperados,
    )


def _norm(texto):
    txt = unicodedata.normalize("NFKD", str(texto or ""))
    txt = "".join(c for c in txt if not unicodedata.combining(c))
    txt = re.sub(r"\s+", " ", txt.upper())
    return txt.strip()


def _to_mm_aaaa(mes, ano):
    m = str(mes).zfill(2)
    a = str(ano)
    if len(a) == 2:
        a = f"20{a}"
    return f"{m}/{a}"


def _data_valida(dia, mes, ano):
    try:
        datetime(int(ano), int(mes), int(dia))
        return True
    except Exception:
        return False


MESES_PT = {
    "JANEIRO": "01", "FEVEREIRO": "02", "MARCO": "03", "MARÇO": "03",
    "ABRIL": "04", "MAIO": "05", "JUNHO": "06", "JULHO": "07",
    "AGOSTO": "08", "SETEMBRO": "09", "OUTUBRO": "10", "NOVEMBRO": "11",
    "DEZEMBRO": "12", "JAN": "01", "FEV": "02", "MAR": "03", "ABR": "04",
    "MAI": "05", "JUN": "06", "JUL": "07", "AGO": "08", "SET": "09",
    "OUT": "10", "NOV": "11", "DEZ": "12",
}


def _ano_competencia_plausivel(ano):
    try:
        return 2000 <= int(ano) <= datetime.now().year + 1
    except Exception:
        return False


def _extrair_horarios_linha(linha):
    """Extrai duas ou mais batidas de uma linha de ponto sem fixar quatro colunas."""
    texto = str(linha or "")
    padrao = r"(?<![\d/.-])(?:[01]?\d|2[0-3])\s*[:hH.;]\s*[0-5]\d(?![\d/])"
    saida = []
    for bruto in re.findall(padrao, texto):
        horario, corrigido = normalizar_horario_ocr(bruto)
        if horario and horario != "00:00":
            saida.append((horario, bruto, corrigido))
    # Em cartões manuscritos o OCR pode remover os dois-pontos. Só aceita
    # tokens de 3/4 dígitos fora de datas/anos e valida o intervalo HH:MM.
    for bruto in re.findall(r"(?<![\d/.-])\d{3,4}(?![\d/.-])", texto):
        if re.fullmatch(r"(?:19|20)\d{2}", bruto):
            continue
        horario, corrigido = normalizar_horario_ocr(bruto)
        if horario and horario != "00:00" and not any(item[0] == horario and item[1] == bruto for item in saida):
            saida.append((horario, bruto, corrigido))
    return saida


def _linha_parece_registro_ponto(linha):
    linha = re.sub(r"\s+", " ", str(linha or "")).strip()
    if not linha:
        return False, ""
    if re.search(r"^\s*[0-3]?\d[/.-][01]?\d(?:[/.-]\d{2,4})?\b", linha):
        return True, "data"
    if re.search(r"^\s*(?:0?[1-9]|[12]\d|3[01])\s+(?:SEG|TER|QUA|QUI|SEX|SAB|SÁB|DOM)\b", linha, re.I):
        return True, "dia_semana"
    if re.search(r"^\s*(?:[1-9]|[12]\d|3[01])\s+.*?(?:[01]?\d|2[0-3])\s*[:hH.;]\s*[0-5]\d", linha, re.I):
        return True, "dia_horario"
    return False, ""


def classificar_layout_cartao_ponto(texto_pagina: str, imagem_info=None) -> str:
    t = _norm(texto_pagina)
    if "CARTAO DE PONTO CALCULADO" in t or "CARTÃO DE PONTO CALCULADO" in t:
        return "cartao_ponto_calculado"
    if "FOLHA DE PONTO INDIVIDUAL" in t or "FOLHA DE PONTO INDIVIDUAL DE TRABALHO" in t:
        return "folha_individual_trabalho"
    if "H-NORMAIS" in t and "H-EXTRAS" in t and "VALE" in t:
        return "tabela_vale_diario"
    if "EMPREGADO:" in t and "FOLHA DE PONTO" in t and ("ALMOCO" in t or "ALMOÇO" in t):
        return "folha_ponto_dac"
    if all(k in t for k in ["ASSINATURA DE:", "LOG DE ASSINATURA", "ASSINADO EM:"]):
        return "log_assinatura_digital"
    if all(k in t for k in ["DADOS DO COLABORADOR", "NOME", "FOLHA DE PONTO"]) and ("PERIODO" in t or "PERÍODO" in t):
        return "cartao_digital_texto_nativo"
    if "DADOS DO COLABORADOR" in t and "REGISTROS" in t:
        return "cartao_digital_texto_nativo"
    if all(k in t for k in ["FUNCION.", "CLIENTE", "PERIODO"]) and ("JORNADA" in t or "HORARIO" in t or "HORÁRIO" in t):
        return "manual_frente"
    if ("2 QUINZENA" in t or "2ª QUINZENA" in t or "2° QUINZENA" in t) and any(k in t for k in ["RECEBI O SALDO", "ASSINATURA DO EMPREGADO", "REGISTRO DE OCORRENCIAS", "REGISTRO DE OCORRÊNCIAS"]):
        return "manual_verso"
    if any(k in t for k in ["ASSINATURA DO EMPREGADO", "ASSINATURA DO FUNCIONARIO", "ASSINATURA DO FUNCIONÁRIO", "ASSINATURA/OBSERVACOES", "ASSINATURA/OBSERVAÇÕES"]):
        return "manual_assinatura_diaria"
    if len(t) < 90:
        return "imagem_escaneada_generica"
    return "desconhecido"


def extrair_nome_cartao_ponto_info(texto_pagina, nomes_esperados=None):
    t = str(texto_pagina or "")
    tn = _norm(t)
    nomes_esperados = nomes_esperados or []

    for nome in nomes_esperados:
        if _norm(nome) and _norm(nome) in tn:
            return {"nome": nome.title(), "confianca": 0.98, "origem": "nome_esperado", "ancora_usada": "lista_esperada"}

    # Muitos cartões impressos apresentam somente a matrícula seguida do
    # nome (sem o rótulo FUNCIONÁRIO/EMPREGADO). Esse padrão é mais forte que
    # uma linha solta do OCR e deve ser avaliado antes das heurísticas amplas.
    padrao_codigo_nome = re.compile(
        r"(?m)^\s*[A-Z0-9]{3,}\s*[-–—:]\s*"
        r"([A-ZÀ-Úa-zà-ú][A-ZÀ-Úa-zà-ú\s.'-]{5,100}?)\s*$"
    )
    for match in padrao_codigo_nome.finditer(t):
        cand = re.sub(r"\s+", " ", match.group(1)).strip(" -–—:")
        if _nome_valido_local(cand):
            return {
                "nome": cand.title(),
                "confianca": 0.94,
                "origem": "codigo_nome",
                "ancora_usada": "codigo_nome",
            }

    stops = r"(FUNCAO|FUNÇÃO|CARGO|PERIODO|PERÍODO|JORNADA|HORARIO|HORÁRIO|CPF|CTPS|CNPJ|EMPRESA)"
    anchors = [
        (r"\bNOME DO EMPREGADO\s*[:\-]?\s*([^\n]{5,100})", "NOME DO EMPREGADO"),
        (r"\bNOME DO COLABORADOR\s*[:\-]?\s*([^\n]{5,100})", "NOME DO COLABORADOR"),
        (r"\bDADOS DO COLABORADOR\s*[:\-]?\s*([^\n]{5,100})", "DADOS DO COLABORADOR"),
        (r"\bFUNCION(?:ARIO|ÁRIO|ARIA|ÁRIA|\.)\s*(?:\(A\))?\s*[:\-]?\s*([^\n]{5,100})", "FUNCIONARIO"),
        (r"\bFUNCION[\w\.º°()ÁÉÍÓÚÃÕÇ-]*\s*[:\-]?\s*([A-ZÀ-Úa-zà-ú][A-ZÀ-Úa-zà-ú\s'\-]{4,100})", "FUNCIONARIO"),
        (r"\bCOLABORADOR\s*[:\-]?\s*([^\n]{5,100})", "COLABORADOR"),
        (r"\bEMPREGADO(?:\s*\(A\))?(?!R)\s*[:\-]?\s*([^\n]{5,100})", "EMPREGADO"),
        (r"\bTRABALHADOR\s*[:\-]?\s*([^\n]{5,100})", "TRABALHADOR"),
        (r"\bNOME\s*[:\-]?\s*([^\n]{5,100})", "NOME"),
    ]

    for pat, anc in anchors:
        m = re.search(pat, t, flags=re.IGNORECASE)
        if not m:
            continue
        raw = re.split(stops, m.group(1), flags=re.IGNORECASE)[0]
        cand = re.sub(r"\s+", " ", raw).strip()
        cand_norm = _norm(cand)
        if len(cand.split()) < 2 or re.search(r"\d{3,}", cand):
            continue
        if any(b in cand_norm for b in ["REGISTRO DE OCORREN", "ASSINATURA DO EMPREGADO", "HORAS EXTRAS", "EMPREGADOR", "RAZAO SOCIAL"]):
            continue
        return {"nome": cand.title(), "confianca": 0.88, "origem": "ancora", "ancora_usada": anc}

    # Fallback tolerante: captura linhas em caixa alta com >=2 palavras, excluindo cabeçalhos comuns.
    linhas = [re.sub(r"\s+", " ", ln).strip() for ln in t.splitlines() if ln and ln.strip()]
    bloqueios = [
        "FOLHA DE PONTO", "ESPELHO DE PONTO", "CARTAO DE PONTO", "CARTÃO DE PONTO", "ASSINATURA", "PERIODO", "PERÍODO", "JORNADA", "HORARIO", "HORÁRIO",
        "ENTRADA", "SAIDA", "SAÍDA", "REGISTRO", "OCORREN", "EMPRESA", "CNPJ", "CPF",
        "LTDA", "EIRELI", "S/A", "HORAS EXTRAS", "TOTAL DE HORAS", "IMP RENDA", "IMPOSTO RENDA", "IRRF", "PREV SOCIAL",
    ]
    for ln in linhas:
        ln_norm = _norm(ln)
        if any(b in ln_norm for b in bloqueios):
            continue
        if re.search(r"\d{3,}", ln):
            continue
        palavras = [p for p in re.split(r"\s+", ln) if p]
        if len(palavras) < 2:
            continue
        alpha_ratio = sum(ch.isalpha() for ch in ln) / max(1, len(ln))
        if alpha_ratio < 0.65:
            continue
        if not _nome_valido_local(ln):
            continue
        if len(ln) < 8 or len(ln) > 80:
            continue
        return {"nome": ln.title(), "confianca": 0.72, "origem": "fallback_linha", "ancora_usada": "linha_caixa_alta"}

    return {"nome": "", "confianca": 0.0, "origem": "heuristica", "ancora_usada": ""}


def extrair_nome_cartao_ponto(texto_pagina, nomes_esperados=None):
    return extrair_nome_cartao_ponto_info(texto_pagina, nomes_esperados=nomes_esperados).get("nome", "")


def _extrair_competencia_cartao_ponto_info_legacy(texto_pagina):
    t = _norm(texto_pagina)
    avisos = []

    # Não aceitar o trecho "02/2026" dentro de uma data completa como
    # "19/02/2026" (caso comum no campo de admissão). A competência deve ser
    # um mês/ano isolado ou, na ausência dele, ser obtida pelo mês textual.
    m = re.search(r"(?<![\d/])\b(0?[1-9]|1[0-2])[/-](\d{4})\b", t)
    if m:
        return {"competencia": _to_mm_aaaa(m.group(1), m.group(2)), "periodo_inicio": "", "periodo_fim": "", "origem": "competencia_numerica", "confianca": 0.95, "avisos": avisos}

    m = re.search(r"(?<![\d/])\b(0?[1-9]|1[0-2])[/-](\d{2})\b", t)
    if m:
        return {"competencia": _to_mm_aaaa(m.group(1), m.group(2)), "periodo_inicio": "", "periodo_fim": "", "origem": "competencia_numerica", "confianca": 0.9, "avisos": avisos}

    meses = {"JANEIRO": "01", "FEVEREIRO": "02", "MARCO": "03", "MARÇO": "03", "ABRIL": "04", "MAIO": "05", "JUNHO": "06", "JULHO": "07", "AGOSTO": "08", "SETEMBRO": "09", "OUTUBRO": "10", "NOVEMBRO": "11", "DEZEMBRO": "12", "JAN": "01"}
    for nome, num in meses.items():
        m = re.search(rf"\b{nome}\s*[/-]?\s*(\d{{4}})\b", t)
        if m:
            return {"competencia": _to_mm_aaaa(num, m.group(1)), "periodo_inicio": "", "periodo_fim": "", "origem": "competencia_textual", "confianca": 0.88, "avisos": avisos}

    datas_brutas = re.findall(r"\b([0-3]?\d)/(0[1-9]|1[0-2])/(\d{2,4})\b", t)
    datas = []
    for dd, mm, aa in datas_brutas:
        ano4 = str(aa).zfill(4)[-4:]
        if _data_valida(dd, mm, ano4):
            datas.append((dd, mm, ano4))
    if len(datas) >= 2:
        d1, m1, a1 = datas[0]
        d2, m2, a2 = datas[1]
        ini = f"{int(d1):02d}/{int(m1):02d}/{a1}"
        fim = f"{int(d2):02d}/{int(m2):02d}/{a2}"
        meses_periodo = [_to_mm_aaaa(mm, aa) for _dd, mm, aa in datas]
        comp = Counter(meses_periodo).most_common(1)[0][0]
        if len(set(meses_periodo)) > 1:
            avisos.append("Período cruza meses diferentes; competência por mês predominante.")
        else:
            avisos.append("Competência extraída por período.")
        return {"competencia": comp, "periodo_inicio": ini, "periodo_fim": fim, "origem": "periodo", "confianca": 0.9, "avisos": avisos}

    return {"competencia": "", "periodo_inicio": "", "periodo_fim": "", "origem": "nao_identificada", "confianca": 0.0, "avisos": avisos}


def extrair_competencia_cartao_ponto_info(texto_pagina):
    t = _norm(texto_pagina)
    avisos = []
    periodo = re.search(
        r"(?:PERIODO|PERÍODO|PERIODO DE REFERENCIA|REFERENCIA|REFERÊNCIA)\s*[:\-]?\s*(?:DE\s*)?"
        r"([0-3]?\d)[/.-]([01]?\d)[/.-](\d{2,4})\s*(?:A|ATE|ATÉ|[-–])\s*"
        r"([0-3]?\d)[/.-]([01]?\d)[/.-](\d{2,4})",
        t,
        flags=re.I,
    )
    if periodo:
        d1, m1, a1, d2, m2, a2 = periodo.groups()
        a1 = f"20{a1}" if len(a1) == 2 else a1
        a2 = f"20{a2}" if len(a2) == 2 else a2
        if (
            _data_valida(d1, m1, a1)
            and _data_valida(d2, m2, a2)
            and _ano_competencia_plausivel(a1)
            and _ano_competencia_plausivel(a2)
        ):
            if (m1, a1) != (m2, a2):
                avisos.append("Período cruza meses; competência definida pelo mês final do período.")
            return {"competencia": _to_mm_aaaa(m2, a2), "periodo_inicio": f"{int(d1):02d}/{int(m1):02d}/{a1}", "periodo_fim": f"{int(d2):02d}/{int(m2):02d}/{a2}", "origem": "periodo_expresso", "confianca": 0.98, "avisos": avisos}
    # Períodos textuais comuns em cartões manuais, por exemplo:
    # "DE 01 A 31 DE AGO/2026" ou "DE 01 A 31 DE AGOSTO/2026".
    periodo_textual = re.search(
        r"(?:PERIODO|PERÍODO\s*[:\-]?\s*)?(?:DE\s+)?\d{1,2}\s+A\s+\d{1,2}\s+DE\s+"
        r"([A-ZÀ-Ú]{3,12})\s*[/\-]\s*(20\d{2})",
        t,
        flags=re.I,
    )
    if periodo_textual:
        mes_nome, ano = periodo_textual.groups()
        mes_num = MESES_PT.get(_norm(mes_nome))
        if mes_num and _ano_competencia_plausivel(ano):
            return {
                "competencia": _to_mm_aaaa(mes_num, ano),
                "periodo_inicio": "",
                "periodo_fim": "",
                "origem": "periodo_textual",
                "confianca": 0.94,
                "avisos": ["Competência extraída por período textual."],
            }
    mes_match = re.search(r"(?:MES|MÊS|COMPETENCIA|COMPETÊNCIA)\s*[:\-]?\s*([A-ZÇÃÁÉÍÓÚ]{3,12})", t)
    ano_match = re.search(r"\bANO\s*[:\-]?\s*(20\d{2})\b", t)
    if mes_match and ano_match and MESES_PT.get(mes_match.group(1)):
        return {"competencia": _to_mm_aaaa(MESES_PT[mes_match.group(1)], ano_match.group(1)), "periodo_inicio": "", "periodo_fim": "", "origem": "mes_ano_campos", "confianca": 0.96, "avisos": avisos}
    for nome, num in MESES_PT.items():
        m = re.search(rf"\b{re.escape(_norm(nome))}\s*[/-]?\s*(20\d{{2}})\b", t)
        if m:
            return {"competencia": _to_mm_aaaa(num, m.group(1)), "periodo_inicio": "", "periodo_fim": "", "origem": "competencia_textual", "confianca": 0.92, "avisos": avisos}
    for m in re.finditer(r"(?<![\d/.-])\b(0?[1-9]|1[0-2])[/-](20\d{2})\b(?![/.-]\d)", t):
        if _ano_competencia_plausivel(m.group(2)):
            return {"competencia": _to_mm_aaaa(m.group(1), m.group(2)), "periodo_inicio": "", "periodo_fim": "", "origem": "competencia_numerica", "confianca": 0.95, "avisos": avisos}
    for m in re.finditer(r"(?<![\d/.-])\b(0?[1-9]|1[0-2])[/-](\d{2})\b(?![/.-]\d)", t):
        ano = f"20{m.group(2)}"
        if _ano_competencia_plausivel(ano):
            return {"competencia": _to_mm_aaaa(m.group(1), ano), "periodo_inicio": "", "periodo_fim": "", "origem": "competencia_numerica", "confianca": 0.88, "avisos": avisos}
    datas = []
    for dd, mm, aa in re.findall(r"\b([0-3]?\d)[/.-]([01]?\d)[/.-](\d{2,4})\b", t):
        ano = f"20{aa}" if len(aa) == 2 else aa
        if _data_valida(dd, mm, ano) and _ano_competencia_plausivel(ano):
            datas.append((dd, mm, ano))
    if datas:
        competencias = [_to_mm_aaaa(mm, aa) for _dd, mm, aa in datas]
        avisos.append("Competência inferida pelas datas dos registros de ponto.")
        return {"competencia": Counter(competencias).most_common(1)[0][0], "periodo_inicio": "", "periodo_fim": "", "origem": "datas_registros", "confianca": 0.78, "avisos": avisos}
    return {"competencia": "", "periodo_inicio": "", "periodo_fim": "", "origem": "nao_identificada", "confianca": 0.0, "avisos": avisos}


def extrair_competencia_cartao_ponto(texto_pagina):
    info = extrair_competencia_cartao_ponto_info(texto_pagina)
    return info["competencia"], info["avisos"]


def _candidatos_horarios_ocr(texto):
    texto = str(texto or "")
    candidatos = re.findall(r"\b\d{1,2}\s*[:.]\s*\d{2}\b", texto)
    candidatos.extend(re.findall(r"\b\d{1,2}\s+h\s*\d{2}\b", texto, flags=re.IGNORECASE))
    # Em documentos manuscritos, o OCR frequentemente remove ':' ou troca
    # 08:00 por 0800/800. Evita anos e datas para não criar horários falsos.
    candidatos.extend(
        valor
        for valor in re.findall(r"(?<![\d/.-])\b\d{3,4}\b(?![\d/.-])", texto)
        if not re.fullmatch(r"(?:19|20)\d{2}", valor)
    )
    return candidatos


def normalizar_horario_ocr(valor):
    original = str(valor or "")
    # Corrige apenas confusões alfanuméricas plausíveis em um token que já
    # está sendo tratado como horário. Não transforma palavras inteiras.
    compacto = re.sub(r"[^0-9A-Za-z]", "", original).upper()
    v = compacto.translate(str.maketrans({"O": "0", "I": "1", "L": "1"}))
    v = re.sub(r"[^\d]", "", v)
    if len(v) < 3:
        return "", False
    if len(v) == 3:
        v = f"0{v}"
    hh, mm = int(v[:2]), int(v[2:4])
    if hh in {72, 73, 76, 77}:
        hh -= 60
    if hh > 23 and hh >= 60:
        hh -= 60
    if hh > 23 or mm > 59:
        return "", False
    out = f"{hh:02d}:{mm:02d}"
    return out, out != original


def _extrair_marcacoes_cartao_ponto_legacy(texto_pagina):
    t = str(texto_pagina or "")
    candidatos = _candidatos_horarios_ocr(t)
    horarios = []
    corrigidos = []
    for c in candidatos:
        h, corr = normalizar_horario_ocr(c)
        if h:
            horarios.append(h)
            if corr:
                corrigidos.append({"original": c, "corrigido": h})
    horarios = sorted(set(horarios))
    qtd = len(horarios)
    # Marcação manual: linha com dia seguido de pelo menos 2 horários (ex.: "15 08:00 12:00")
    linhas = [re.sub(r"\s+", " ", ln).strip() for ln in t.splitlines() if ln and ln.strip()]
    linhas_marcacao_manual = 0
    for ln in linhas:
        if not re.search(r"^\s*\d{1,2}\b", ln):
            continue
        hs = _candidatos_horarios_ocr(ln)
        if len(hs) >= 2:
            linhas_marcacao_manual += 1
    marcacao_manual_detectada = linhas_marcacao_manual > 0

    linhas_com_4 = 0
    linhas_minuto_zero = 0
    linhas_minuto_redondo = 0
    for ln in linhas:
        if not re.search(r"^\s*\d{1,2}\b", ln):
            continue
        hs = _candidatos_horarios_ocr(ln)
        hs_norm = []
        for hraw in hs[:4]:
            hnorm, _ = normalizar_horario_ocr(hraw)
            if hnorm:
                hs_norm.append(hnorm)
        if len(hs_norm) >= 4:
            linhas_com_4 += 1
            if all(h.endswith(":00") for h in hs_norm[:4]):
                linhas_minuto_zero += 1
            # "Horario britanico": minutos excessivamente redondos e repetitivos.
            mins = [int(h.split(":")[1]) for h in hs_norm[:4]]
            if all(m in {0, 5, 10, 15, 20, 30, 40, 45, 50, 55} for m in mins):
                linhas_minuto_redondo += 1

    ratio_zero = (linhas_minuto_zero / max(1, linhas_com_4))
    ratio_redondo = (linhas_minuto_redondo / max(1, linhas_com_4))
    indicio_britanico = (
        (linhas_com_4 >= 5 and ratio_zero >= 0.80)
        or (linhas_com_4 >= 5 and ratio_redondo >= 0.90)
    )

    marcacoes_ok = ((qtd >= 8) or (marcacao_manual_detectada and qtd >= 2)) and (not indicio_britanico)
    return {
        "marcacoes_encontradas": marcacoes_ok,
        "qtd_horarios": qtd,
        "horarios": horarios,
        "horarios_corrigidos": corrigidos,
        "marcacao_manual_detectada": marcacao_manual_detectada,
        "linhas_marcacao_manual": linhas_marcacao_manual,
        "indicio_rasura_horario_britanico": indicio_britanico,
        "rasura_motivo": "Indício de horário britânico: horários redondos e repetitivos (ex.: 08:00 12:00 13:00 17:00)." if indicio_britanico else "",
        "confianca": min(1.0, qtd / 24.0),
    }


def extrair_marcacoes_cartao_ponto(texto_pagina):
    t = str(texto_pagina or "")
    linhas = [re.sub(r"\s+", " ", linha).strip() for linha in t.splitlines() if linha and linha.strip()]
    horarios_todos = []
    corrigidos = []
    registros_dia = []
    tuplas_dia = []
    for linha in linhas:
        eh_registro, origem = _linha_parece_registro_ponto(linha)
        if not eh_registro:
            continue
        infos = _extrair_horarios_linha(linha)
        horarios = [item[0] for item in infos]
        if len(horarios) < 2:
            continue
        horarios_todos.extend(horarios)
        corrigidos.extend({"original": bruto, "corrigido": horario} for horario, bruto, corrigido in infos if corrigido)
        dia_match = re.match(r"^\s*([0-3]?\d(?:[/.-][01]?\d(?:[/.-]\d{2,4})?)?)", linha)
        dia = dia_match.group(1) if dia_match else str(len(registros_dia) + 1)
        registros_dia.append({"dia": dia, "horarios": horarios, "origem": origem})
        if len(horarios) >= 4:
            tuplas_dia.append(tuple(horarios[:4]))

    # Quando o OCR achatou a tabela, tenta separar por datas/dias antes de
    # cair no contador global de horários.
    if not registros_dia:
        texto_flat = re.sub(r"\s+", " ", t)
        marcadores = list(re.finditer(r"\b(?:[0-3]?\d[/.-][01]?\d[/.-]\d{2,4}|(?:[1-9]|[12]\d|3[01])\s+(?:SEG|TER|QUA|QUI|SEX|SAB|SÁB|DOM)\b)", texto_flat, flags=re.I))
        for indice, marcador in enumerate(marcadores):
            fim = marcadores[indice + 1].start() if indice + 1 < len(marcadores) else min(len(texto_flat), marcador.start() + 260)
            trecho = texto_flat[marcador.start():fim]
            infos = _extrair_horarios_linha(trecho)
            horarios = [item[0] for item in infos[:8]]
            if len(horarios) < 2:
                continue
            registros_dia.append({"dia": marcador.group(0), "horarios": horarios, "origem": "segmentacao_flat"})
            horarios_todos.extend(horarios)
            corrigidos.extend({"original": bruto, "corrigido": horario} for horario, bruto, corrigido in infos[:8] if corrigido)
            if len(horarios) >= 4:
                tuplas_dia.append(tuple(horarios[:4]))

    if not registros_dia:
        for bruto in re.findall(r"(?<![\d/.-])(?:[01]?\d|2[0-3])\s*[:hH.;]\s*[0-5]\d(?![\d/])", t):
            horario, corrigido = normalizar_horario_ocr(bruto)
            if horario and horario != "00:00":
                horarios_todos.append(horario)
                if corrigido:
                    corrigidos.append({"original": bruto, "corrigido": horario})

    repeticao = 0.0
    padrao_repetido = None
    indicio_britanico = False
    if len(tuplas_dia) >= 8:
        padrao_repetido, quantidade = Counter(tuplas_dia).most_common(1)[0]
        repeticao = quantidade / max(1, len(tuplas_dia))
        indicio_britanico = quantidade >= 6 and repeticao >= 0.80
    dias = len(registros_dia)
    qtd = len(horarios_todos)
    marcacoes_ok = (dias >= 1 and qtd >= 2 and not indicio_britanico) if registros_dia else (qtd >= 6 and not indicio_britanico)
    confianca = min(1.0, 0.45 + dias / 20.0 + min(qtd, 40) / 100.0) if registros_dia else min(0.68, qtd / 24.0)
    return {
        "marcacoes_encontradas": bool(marcacoes_ok),
        "qtd_horarios": int(qtd),
        "horarios": horarios_todos,
        "horarios_unicos": sorted(set(horarios_todos)),
        "horarios_corrigidos": corrigidos,
        "marcacao_manual_detectada": bool(registros_dia),
        "linhas_marcacao_manual": int(dias),
        "dias_com_marcacao": int(dias),
        "registros_dia": registros_dia,
        "indicio_rasura_horario_britanico": bool(indicio_britanico),
        "repeticao_padrao_batidas": round(repeticao, 4),
        "padrao_repetido": list(padrao_repetido) if padrao_repetido else [],
        "rasura_motivo": f"Indício de horário britânico: o mesmo conjunto de batidas se repete em {repeticao:.0%} dos dias analisados." if indicio_britanico else "",
        "confianca": round(float(confianca), 4),
    }


def contar_dias_com_marcacao_completa_cartao_ponto(page, imagem, limiar_ink=60):
    """Conta linhas com as quatro células principais preenchidas.

    Os cartões manuais deste modelo têm duas tabelas (1ª e 2ª quinzena).
    A contagem de horários distintos não representa a quantidade de dias
    marcados, pois horários iguais se repetem em vários dias. Para evitar
    esse erro, usa as coordenadas nativas do PDF para localizar cada linha e
    mede a tinta nas quatro células de Manhã/Tarde da imagem normalizada.
    """
    if page is None or imagem is None or getattr(imagem, "size", 0) == 0:
        return {"qtd_marcacoes_completas": 0, "dias_completos": []}

    rotacao = detectar_rotacao_conteudo_pdf(page)
    if rotacao not in {90, -90}:
        return {"qtd_marcacoes_completas": 0, "dias_completos": []}

    words = page.get_text("words") or []
    if not words:
        return {"qtd_marcacoes_completas": 0, "dias_completos": []}

    try:
        page_w = float(page.rect.width)
        page_h = float(page.rect.height)
        # O detector é baseado no formulário padrão Carta (612 x 792 pt),
        # mas mantém proporção para PDFs equivalentes em outra escala.
        form_scale = page_h / 792.0
        image_scale = (imagem.shape[1] / page_h) if rotacao == 90 else (imagem.shape[0] / page_h)
        if image_scale <= 0:
            return {"qtd_marcacoes_completas": 0, "dias_completos": []}

        gray = cv2.cvtColor(imagem, cv2.COLOR_BGR2GRAY) if len(imagem.shape) == 3 else imagem
        tinta = (gray < 190).astype(np.uint8) * 255
        # Remove linhas impressas para não considerar a grade como marcação.
        k_h = max(15, int(round(25 * image_scale / 2.5)))
        k_v = max(15, int(round(25 * image_scale / 2.5)))
        linhas_h = cv2.morphologyEx(tinta, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (k_h, 1)))
        linhas_v = cv2.morphologyEx(tinta, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, k_v)))
        tinta = cv2.bitwise_and(tinta, cv2.bitwise_not(cv2.bitwise_or(linhas_h, linhas_v)))

        def centro_palavra(word):
            return (float(word[0]) + float(word[2])) / 2.0, (float(word[1]) + float(word[3])) / 2.0

        def ajustar_linha(dias, faixa_y):
            pontos = []
            for word in words:
                bruto = str(word[4] or "").strip()
                if not re.fullmatch(r"\d{1,2}", bruto):
                    continue
                dia = int(bruto)
                if dia not in dias:
                    continue
                _, cy = centro_palavra(word)
                if faixa_y[0] * form_scale <= cy <= faixa_y[1] * form_scale:
                    cx, _ = centro_palavra(word)
                    pontos.append((dia, cx))
            if len(pontos) < 3:
                return None
            xs = np.asarray([p[0] for p in pontos], dtype=float)
            ys = np.asarray([p[1] for p in pontos], dtype=float)
            coef = np.polyfit(xs, ys, 1)
            # As linhas estão orientadas de cima para baixo no PDF nativo.
            if abs(float(coef[0])) < 1.0 or float(coef[0]) >= 0:
                return None
            return float(coef[0]), float(coef[1])

        def original_para_imagem(x, y):
            if rotacao == 90:
                return y * image_scale, (page_w - x) * image_scale
            return (page_h - y) * image_scale, x * image_scale

        def contar_bloco(dias, faixa_y, faixas_colunas):
            ajuste = ajustar_linha(dias, faixa_y)
            if not ajuste:
                return []
            inclinacao, intercepto = ajuste
            completos = []
            # Tamanho observado do traço manuscrito/da célula no formulário.
            meia_largura_linha = 7.0 * form_scale
            limiar = max(45, int(round(limiar_ink * (image_scale / 2.5) ** 2)))
            for dia in dias:
                centro_x = inclinacao * dia + intercepto
                preenchidas = []
                for y1, y2 in faixas_colunas:
                    x1, y1_img = original_para_imagem(centro_x + meia_largura_linha, y1 * form_scale)
                    x2, y2_img = original_para_imagem(centro_x - meia_largura_linha, y2 * form_scale)
                    xa, xb = sorted((int(round(x1)) + 5, int(round(x2)) - 5))
                    ya, yb = sorted((int(round(y1_img)) + 4, int(round(y2_img)) - 4))
                    if xb <= xa or yb <= ya:
                        preenchidas.append(0)
                        continue
                    preenchidas.append(int((tinta[ya:yb, xa:xb] > 0).sum()))
                if all(valor >= limiar for valor in preenchidas):
                    completos.append(dia)
            return completos

        blocos = [
            # 2ª quinzena: dias 16 a 31; 1ª quinzena: dias 1 a 15.
            (list(range(16, 32)), (105, 150), [(140, 178), (178, 212), (212, 246), (246, 281)]),
            (list(range(1, 16)), (425, 470), [(445, 480), (480, 515), (515, 550), (550, 585)]),
        ]
        completos = []
        for dias, faixa_y, faixas_colunas in blocos:
            completos.extend(contar_bloco(dias, faixa_y, faixas_colunas))
        completos = sorted(set(completos))
        return {"qtd_marcacoes_completas": len(completos), "dias_completos": completos}
    except Exception:
        return {"qtd_marcacoes_completas": 0, "dias_completos": []}


def combinar_marcacoes_cartao_ponto(*resultados):
    """Combina marcações do texto nativo e do OCR visual da mesma página."""
    validos = [item or {} for item in resultados if item]
    # Texto nativo e OCR visual normalmente representam a mesma página. Não
    # somamos os dois resultados (isso duplicaria cada batida), mas também não
    # usamos ``set`` no resultado escolhido: o mesmo horário pode ocorrer em
    # vários dias e cada ocorrência precisa ser contabilizada.
    melhor = max(validos, key=lambda item: float(item.get("confianca") or 0.0), default={})
    fonte = melhor if melhor.get("horarios") else next(
        (item for item in validos if item.get("horarios")), {}
    )
    horarios = list(fonte.get("horarios") or [])
    horarios_unicos = sorted(set(horarios))
    corrigidos = []
    vistos_corrigidos = set()
    for item in validos:
        for correcao in item.get("horarios_corrigidos") or []:
            chave = (correcao.get("original"), correcao.get("corrigido"))
            if chave not in vistos_corrigidos:
                vistos_corrigidos.add(chave)
                corrigidos.append(correcao)
    return {
        "marcacoes_encontradas": bool(horarios) and bool(
            melhor.get("marcacoes_encontradas")
            or fonte.get("marcacoes_encontradas")
            or any(bool(item.get("marcacoes_encontradas")) for item in validos)
        ),
        "qtd_horarios": len(horarios),
        "horarios": horarios,
        "horarios_unicos": horarios_unicos,
        "dias_com_marcacao": int(fonte.get("dias_com_marcacao") or melhor.get("dias_com_marcacao") or 0),
        "registros_dia": list(fonte.get("registros_dia") or melhor.get("registros_dia") or []),
        "horarios_corrigidos": corrigidos,
        "marcacao_manual_detectada": any(bool(item.get("marcacao_manual_detectada")) for item in validos),
        "linhas_marcacao_manual": max([int(item.get("linhas_marcacao_manual") or 0) for item in validos] or [0]),
        "indicio_rasura_horario_britanico": any(bool(item.get("indicio_rasura_horario_britanico")) for item in validos),
        "rasura_motivo": next((item.get("rasura_motivo") for item in validos if item.get("rasura_motivo")), ""),
        "confianca": max(float(melhor.get("confianca") or 0.0), min(1.0, len(horarios) / 24.0)),
    }


def extrair_campos_texto_nativo_cartao(texto, layout):
    nome_info = extrair_nome_cartao_ponto_info(texto)
    comp_info = extrair_competencia_cartao_ponto_info(texto)
    marc = extrair_marcacoes_cartao_ponto(texto)
    ass = {"assinatura": False, "assinatura_tipo": "ausente", "assinatura_origem": "nao_identificada", "assinatura_confianca": 0.0, "assinatura_zona": "desconhecida", "assinatura_bbox": []}
    if layout == "log_assinatura_digital":
        m_nome = re.search(r"ASSINATURA\s+DE:\s*(.+)", str(texto or ""), flags=re.IGNORECASE)
        nome = (m_nome.group(1).strip() if m_nome else "") or nome_info.get("nome") or ""
        ass = {
            "assinatura": True,
            "assinatura_tipo": "assinatura_digital",
            "assinatura_origem": "texto_nativo_log",
            "assinatura_confianca": 0.99,
            "assinatura_zona": "texto_digital",
            "assinatura_bbox": [],
        }
        return {
            "nome_info": {"nome": nome.title() if nome else "", "confianca": 0.95, "origem": "texto_nativo_log", "ancora_usada": "ASSINATURA DE"},
            "competencia_info": comp_info,
            "marcacoes_info": marc,
            "assinatura_info": ass,
        }
    if "ASSINATURA DE:" in _norm(texto) and "ASSINADO EM:" in _norm(texto):
        ass.update({"assinatura": True, "assinatura_tipo": "assinatura_digital", "assinatura_origem": "texto_nativo_log", "assinatura_confianca": 0.95, "assinatura_zona": "texto_digital"})
    return {"nome_info": nome_info, "competencia_info": comp_info, "marcacoes_info": marc, "assinatura_info": ass}


def recortar_area_documento(imagem):
    if imagem is None or imagem.size == 0:
        return imagem, [0, 0, 0, 0]
    gray = cv2.cvtColor(imagem, cv2.COLOR_BGR2GRAY) if len(imagem.shape) == 3 else imagem
    _, th = cv2.threshold(gray, 245, 255, cv2.THRESH_BINARY_INV)
    th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)), iterations=2)
    cnts, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        h, w = gray.shape[:2]
        return imagem, [0, 0, w, h]
    c = max(cnts, key=cv2.contourArea)
    x, y, w, h = cv2.boundingRect(c)
    px, py = max(10, int(w * 0.02)), max(10, int(h * 0.02))
    x1, y1 = max(0, x - px), max(0, y - py)
    x2, y2 = min(imagem.shape[1], x + w + px), min(imagem.shape[0], y + h + py)
    crop = imagem[y1:y2, x1:x2]
    return cv2.convertScaleAbs(crop, alpha=1.15, beta=8), [x1, y1, x2, y2]


def diagnosticar_pagina_cartao(page, page_index):
    texto_nativo = (page.get_text("text") or "").strip()
    texto_len = len(texto_nativo)
    norm = _norm(texto_nativo)
    tem_chaves = sum(1 for p in PALAVRAS_CHAVE_CARTAO if _norm(p) in norm) >= 3
    precisa_ocr = not (texto_len >= 120 and tem_chaves)

    if "ASSINATURA DE:" in norm and "LOG DE ASSINATURA" in norm:
        tipo_inicial = "log_assinatura_digital"
        motivo = "log_digital_textual"
        precisa_ocr = False
    elif all(k in norm for k in ["DADOS DO COLABORADOR", "NOME", "FOLHA DE PONTO"]):
        tipo_inicial = "cartao_digital_texto_nativo"
        motivo = "texto_nativo_estruturado"
        precisa_ocr = False
    elif precisa_ocr:
        tipo_inicial = "imagem_escaneada"
        motivo = "texto_nativo_insuficiente"
    else:
        tipo_inicial = "cartao_texto_nativo"
        motivo = "texto_nativo_suficiente"

    return {
        "pagina": int(page_index) + 1,
        "texto_nativo": texto_nativo,
        "texto_nativo_len": texto_len,
        "tem_texto_nativo": texto_len > 0,
        "precisa_ocr": bool(precisa_ocr),
        "tipo_inicial": tipo_inicial,
        "motivo": motivo,
    }


def detectar_rotacao_conteudo_pdf(page):
    """Detecta páginas escaneadas com o conteúdo girado, mesmo com /Rotate=0."""
    try:
        linhas = []
        for bloco in page.get_text("dict").get("blocks", []):
            linhas.extend(bloco.get("lines", []))
        horizontal = 0
        vertical = 0
        direcao_vertical = 0.0
        for linha in linhas:
            texto = str("".join(str(span.get("text") or "") for span in linha.get("spans", []))).strip()
            direcao = linha.get("dir") or (1.0, 0.0)
            if len(texto) < 2:
                continue
            dx, dy = float(direcao[0]), float(direcao[1])
            peso = max(1, len(texto))
            if abs(dy) > abs(dx) * 1.35:
                vertical += peso
                direcao_vertical += dy * peso
            elif abs(dx) > abs(dy) * 1.35:
                horizontal += peso

        if vertical < 40 or vertical < horizontal * 1.35:
            return 0
        return 90 if direcao_vertical >= 0 else -90
    except Exception:
        return 0


def normalizar_orientacao_pagina_cartao(page, imagem):
    rotacao = detectar_rotacao_conteudo_pdf(page)
    if rotacao == 90:
        return cv2.rotate(imagem, cv2.ROTATE_90_COUNTERCLOCKWISE), rotacao
    if rotacao == -90:
        return cv2.rotate(imagem, cv2.ROTATE_90_CLOCKWISE), rotacao
    # PDFs escaneados normalmente não carregam a direção do texto nos
    # metadados. Antes de decidir a orientação, usa somente a área útil (e
    # não a folha A4 inteira), depois compara OCR leve nas quatro rotações.
    rotacao_visual = detectar_rotacao_visual_cartao(imagem)
    if rotacao_visual == 90:
        return cv2.rotate(imagem, cv2.ROTATE_90_CLOCKWISE), rotacao_visual
    if rotacao_visual == -90:
        return cv2.rotate(imagem, cv2.ROTATE_90_COUNTERCLOCKWISE), rotacao_visual
    if rotacao_visual == 180:
        return cv2.rotate(imagem, cv2.ROTATE_180), rotacao_visual
    return imagem, 0


def detectar_rotacao_visual_cartao(imagem):
    """Escolhe a orientação de uma página escaneada usando a área útil.

    O score combina palavras estruturais do cartão com quantidade de texto.
    O OCR é deliberadamente pequeno e só é usado para orientação; a leitura
    detalhada continua ocorrendo depois nos recortes da página normalizada.
    """
    if imagem is None or getattr(imagem, "size", 0) == 0:
        return 0
    try:
        info = recortar_area_util_documento(imagem)
        area = info.get("imagem")
        if area is None or getattr(area, "size", 0) == 0:
            area = imagem
        max_lado = 1500
        h, w = area.shape[:2]
        escala = min(1.0, max_lado / max(h, w))
        if escala < 0.99:
            area = cv2.resize(area, (max(1, int(w * escala)), max(1, int(h * escala))), interpolation=cv2.INTER_AREA)
        candidatos = [
            (0, area),
            (90, cv2.rotate(area, cv2.ROTATE_90_CLOCKWISE)),
            (180, cv2.rotate(area, cv2.ROTATE_180)),
            (-90, cv2.rotate(area, cv2.ROTATE_90_COUNTERCLOCKWISE)),
        ]
        palavras = ("CARTAO", "PONTO", "FUNCIONARIO", "EMPREGADO", "COLABORADOR", "DIA", "ENTRADA", "SAIDA", "ASSINATURA", "NUNES")
        scores = []
        for angulo, candidato in candidatos:
            texto = pytesseract.image_to_string(candidato, lang="por", config="--oem 1 --psm 11") or ""
            normalizado = _norm(texto)
            hits = sum(1 for palavra in palavras if palavra in normalizado)
            linhas = sum(1 for linha in texto.splitlines() if len(linha.strip()) >= 3)
            score = hits * 12 + min(20, linhas) + min(12, len(texto.strip()) / 80.0)
            scores.append((score, hits, angulo, texto))
        scores.sort(key=lambda item: (item[0], item[1]), reverse=True)
        melhor = scores[0]
        # Sem evidência textual suficiente, não força rotação e preserva o
        # fallback posterior por layout/células.
        if melhor[1] == 0 and melhor[0] < 12:
            return 0
        print(f"[CARTAO] orientação visual: escolhida={melhor[2]:+d} score={melhor[0]:.1f} hits={melhor[1]}")
        return int(melhor[2])
    except Exception as exc:
        print(f"[CARTAO] orientação visual indisponível: {exc}")
        return 0


def renderizar_pagina_fitz(page, dpi=200, normalizar_orientacao=True):
    matrix = fitz.Matrix(dpi / 72.0, dpi / 72.0)
    pix = page.get_pixmap(matrix=matrix, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:
        imagem = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
    else:
        imagem = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    if normalizar_orientacao:
        imagem, rotacao = normalizar_orientacao_pagina_cartao(page, imagem)
        if rotacao:
            print(f"[CARTAO] orientação do conteúdo normalizada: {rotacao:+d} graus")
    return imagem


def renderizar_pagina_pdf(pdf_path, page_index, dpi=200):
    with fitz.open(pdf_path) as doc:
        page = doc[page_index]
        return renderizar_pagina_fitz(page, dpi=dpi)


def preparar_imagem_cartao_manual(caminho_pdf, pagina, dpi=350):
    """
    Prepara recortes visuais para modo manual_escaneado_visual usando PyMuPDF.
    """
    img = renderizar_pagina_pdf(caminho_pdf, max(0, int(pagina) - 1), dpi=dpi)
    if img is None:
        return {"pagina_inteira": None, "cabecalho": None, "faixa_empregado": None, "tabela": None, "rodape": None}
    info = recortar_area_util_documento(img)
    base = info.get("imagem")
    if base is None or getattr(base, "size", 0) == 0:
        return {"pagina_inteira": None, "cabecalho": None, "faixa_empregado": None, "tabela": None, "rodape": None}

    gray = cv2.cvtColor(base, cv2.COLOR_BGR2GRAY) if len(base.shape) == 3 else base
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    gray = clahe.apply(gray)
    den = cv2.fastNlMeansDenoising(gray, h=7)
    proc = cv2.cvtColor(den, cv2.COLOR_GRAY2BGR)

    h, w = proc.shape[:2]
    def r(y1, y2, x1=0.0, x2=1.0):
        return proc[int(h * y1):int(h * y2), int(w * x1):int(w * x2)]

    return {
        "pagina_inteira": proc,
        "cabecalho": r(0.00, 0.35),
        # No modelo manual rotacionado, o campo EMPREGADO ocupa uma linha
        # mais alta do que o recorte antigo. O recorte anterior cortava o
        # primeiro nome e misturava o cabeçalho "EMPREGADOR" à escrita.
        "nome_htr": r(0.10, 0.21, 0.53, 0.94),
        "faixa_empregado": r(0.06, 0.36),
        "faixa_empregado_esquerda": r(0.06, 0.36, 0.00, 0.62),
        "faixa_empregado_direita": r(0.06, 0.36, 0.38, 1.00),
        "tabela": r(0.28, 0.82),
        "rodape": r(0.78, 1.00),
    }


def preprocessar_cartao_ponto_imagem(imagem):
    passos = []
    gray = cv2.cvtColor(imagem, cv2.COLOR_BGR2GRAY) if len(imagem.shape) == 3 else imagem.copy()
    passos.append("gray")
    gray = cv2.convertScaleAbs(gray, alpha=1.25, beta=10)
    passos.append("contraste")
    blur_bg = cv2.medianBlur(gray, 31)
    sem_sombra = cv2.divide(gray, blur_bg, scale=255)
    passos.append("reducao_sombra")
    binaria = cv2.adaptiveThreshold(sem_sombra, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 35, 12)
    passos.append("threshold")
    binaria = cv2.morphologyEx(binaria, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2)))
    passos.append("ruido_leve")
    return {"imagem_processada": binaria, "preprocessamentos": passos}


def recortar_area_documento_cartao(imagem):
    info = recortar_area_util_documento(imagem)
    crop, bbox = info["imagem"], info["bbox"]
    return {
        "imagem_recortada": crop,
        "bbox": bbox,
        "recorte_aplicado": bool(info.get("aplicou_recorte")),
        "percentual_area_util": float(info.get("percentual_area_util") or 1.0),
    }


def recortar_area_util_documento(imagem):
    if imagem is None or imagem.size == 0:
        return {"imagem": imagem, "bbox": [0, 0, 0, 0], "aplicou_recorte": False, "percentual_area_util": 0.0}
    gray = cv2.cvtColor(imagem, cv2.COLOR_BGR2GRAY) if len(imagem.shape) == 3 else imagem
    _, th = cv2.threshold(gray, 245, 255, cv2.THRESH_BINARY_INV)
    th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11)), iterations=2)
    cnts, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    h, w = gray.shape[:2]
    if not cnts:
        return {"imagem": imagem, "bbox": [0, 0, w, h], "aplicou_recorte": False, "percentual_area_util": 1.0}
    area_total = max(1, w * h)
    maior_area = max(cv2.contourArea(c) for c in cnts)
    candidatos = []
    for c in cnts:
        x, y, bw, bh = cv2.boundingRect(c)
        caixa_area = bw * bh
        # Mantém blocos/cartões separados na mesma página, descartando
        # apenas riscos e ruído muito pequeno.
        if caixa_area >= area_total * 0.004 and caixa_area >= maior_area * 0.04 and bw >= max(24, int(w * 0.035)) and bh >= max(18, int(h * 0.02)):
            candidatos.append((x, y, bw, bh))
    if not candidatos:
        x, y, bw, bh = cv2.boundingRect(max(cnts, key=cv2.contourArea))
        candidatos = [(x, y, bw, bh)]
    x1 = min(item[0] for item in candidatos)
    y1 = min(item[1] for item in candidatos)
    x2 = max(item[0] + item[2] for item in candidatos)
    y2 = max(item[1] + item[3] for item in candidatos)
    bw, bh = x2 - x1, y2 - y1
    pad_x, pad_y = max(8, int(bw * 0.015)), max(8, int(bh * 0.015))
    x1, y1 = max(0, x1 - pad_x), max(0, y1 - pad_y)
    x2, y2 = min(w, x2 + pad_x), min(h, y2 + pad_y)
    area_util = max(1, (x2 - x1) * (y2 - y1))
    pct = float(area_util / area_total)
    crop = imagem[y1:y2, x1:x2]
    aplicou = (x1 > 0 or y1 > 0 or x2 < w or y2 < h)
    regioes_locais = []
    for rx, ry, rw, rh in candidatos:
        lx1, ly1 = max(0, rx - x1), max(0, ry - y1)
        lx2, ly2 = min(x2 - x1, rx + rw - x1), min(y2 - y1, ry + rh - y1)
        if lx2 - lx1 >= 24 and ly2 - ly1 >= 18:
            regioes_locais.append([lx1, ly1, lx2 - lx1, ly2 - ly1])
    return {
        "imagem": crop,
        "bbox": [x1, y1, x2, y2],
        "aplicou_recorte": aplicou,
        "percentual_area_util": round(pct, 4),
        "qtd_regioes": len(candidatos),
        "regioes": [list(item) for item in candidatos],
        "regioes_locais": regioes_locais,
    }


def gerar_recortes_cartao_ponto(imagem_recortada, regioes=None):
    h, w = imagem_recortada.shape[:2]
    def rec(x1, y1, x2, y2):
        return imagem_recortada[int(h * y1):int(h * y2), int(w * x1):int(w * x2)]
    out = {"pagina_inteira_recortada": imagem_recortada}
    for nome, (x1, y1, x2, y2) in RECORTE_CFG.items():
        out[nome] = rec(x1, y1, x2, y2)
    # Regiões encontradas automaticamente são mantidas separadas para que um
    # cartão pequeno não seja diluído no espaço branco ou misturado a outro
    # cartão na mesma página. O fluxo antigo continua usando o recorte unido.
    regioes_imagem = []
    regioes_bbox = []
    for regiao in (regioes or []):
        try:
            x, y, rw, rh = [int(v) for v in regiao]
        except (TypeError, ValueError):
            continue
        x1, y1 = max(0, x), max(0, y)
        x2, y2 = min(w, x + rw), min(h, y + rh)
        if x2 - x1 < 24 or y2 - y1 < 18:
            continue
        regioes_imagem.append(imagem_recortada[y1:y2, x1:x2])
        regioes_bbox.append([x1, y1, x2, y2])
    out["regioes_documento"] = regioes_imagem
    out["regioes_documento_bbox"] = regioes_bbox
    return out


def _ocr_tesseract_imagem(imagem):
    proc = preprocessar_cartao_ponto_imagem(imagem)["imagem_processada"]
    try:
        return pytesseract.image_to_string(proc, lang="por", config="--oem 3 --psm 6")
    except Exception:
        return ""


def executar_ocr_regioes_cartao_ponto(imagem_recortada):
    recortes = gerar_recortes_cartao_ponto(imagem_recortada)
    metodos = []
    linhas = []
    textos = {}
    qualidade = 0.0
    print(f"[CARTAO] PaddleOCR: {'disponível' if paddle_disponivel() else 'indisponível'}")
    auxiliares_ativos = str(os.getenv("CARTAO_PONTO_OCR_AUXILIARES", "0")).strip().lower() in {"1", "true", "sim", "yes"}
    if auxiliares_ativos:
        print(f"[CARTAO] EasyOCR: {'disponível' if easyocr_disponivel() else 'indisponível'}")
        print(f"[CARTAO] docTR: {'disponível' if doctr_disponivel() else 'indisponível'}")
        print(f"[CARTAO] Surya OCR: {'disponível' if surya_disponivel() else 'indisponível'}")
    else:
        print("[CARTAO] OCR auxiliares: desativados (PP-OCRv5 + Tesseract + TrOCR)")
    print("[CARTAO] OCR região topo")
    print("[CARTAO] OCR região tabela")
    print("[CARTAO] OCR região rodapé")

    def absorver_resultado(resultado, regiao):
        nonlocal qualidade
        metodo = resultado.get("metodo", "")
        texto_resultado = str(resultado.get("texto") or "").strip()
        if texto_resultado and metodo in {"paddleocr", "easyocr", "doctr", "surya"}:
            metodos.append(metodo)
            qualidade = max(qualidade, float(resultado.get("qualidade") or 0))
            for ln in resultado.get("linhas", []):
                item = dict(ln)
                item["regiao"] = regiao
                item["metodo"] = metodo
                linhas.append(item)
        return texto_resultado

    for nome, img in {"total": imagem_recortada, **recortes}.items():
        partes_texto = []
        texto = absorver_resultado(executar_paddleocr_imagem(img, lang="pt"), nome)
        if texto:
            partes_texto.append(texto)
        texto_combinado = "\n".join(partes_texto).strip()

        if auxiliares_ativos and len(texto_combinado) < 30:
            easy = absorver_resultado(executar_easyocr_imagem(img, lang=("pt", "en")), nome)
            if easy:
                partes_texto.append(easy)
            texto_combinado = "\n".join(partes_texto).strip()

        if auxiliares_ativos and len(texto_combinado) < 30:
            doctr = absorver_resultado(executar_doctr_imagem(img), nome)
            if doctr:
                partes_texto.append(doctr)
            texto_combinado = "\n".join(partes_texto).strip()

        if auxiliares_ativos and len(texto_combinado) < 30:
            surya = absorver_resultado(executar_surya_ocr_imagem(img), nome)
            if surya:
                partes_texto.append(surya)
            texto_combinado = "\n".join(partes_texto).strip()

        if len(texto_combinado) < 30:
            tess = _ocr_tesseract_imagem(img)
            if tess:
                metodos.append("tesseract")
                partes_texto.append(tess)
                qualidade = max(qualidade, min(1.0, len(tess) / 1200.0))
        textos[f"texto_{nome}"] = "\n".join(partes_texto).strip()
    return {
        "texto_total": textos.get("texto_total", ""),
        "texto_topo": textos.get("texto_topo", ""),
        "texto_cabecalho_esquerdo": textos.get("texto_cabecalho_esquerdo", ""),
        "texto_tabela": textos.get("texto_tabela", ""),
        "texto_coluna_assinatura": textos.get("texto_coluna_assinatura", ""),
        "texto_rodape": textos.get("texto_rodape", ""),
        "linhas": linhas,
        "qualidade": round(qualidade, 4),
        "metodos_usados": sorted(set(metodos)) or ["tesseract"],
        "recortes": recortes,
    }


def extrair_nome_cartao_ponto_por_regiao(resultado_ocr, nomes_esperados=None):
    textos = "\n".join([
        resultado_ocr.get("texto_topo", ""),
        resultado_ocr.get("texto_cabecalho_esquerdo", ""),
        resultado_ocr.get("texto_total", ""),
    ])
    nomes_esperados = nomes_esperados or []
    norm_total = _norm(textos)
    for nome in nomes_esperados:
        if fuzz.partial_ratio(_norm(nome), norm_total) >= 75:
            return {"nome": nome.title(), "nome_encontrado": True, "origem": "nome_esperado", "confianca": 0.9}
    info = extrair_nome_cartao_ponto_info(textos)
    if info.get("nome"):
        return {"nome": info["nome"], "nome_encontrado": True, "origem": "topo" if "NOME" in _norm(resultado_ocr.get("texto_topo", "")) else "cabecalho_esquerdo", "confianca": info.get("confianca", 0.0)}
    linhas = resultado_ocr.get("linhas", [])
    for idx, linha in enumerate(linhas):
        if any(a in _norm(linha.get("texto", "")) for a in ["FUNCIONARIO", "FUNCION.", "COLABORADOR", "EMPREGADO", "NOME"]):
            for cand in [linha.get("texto", ""), linhas[idx + 1].get("texto", "") if idx + 1 < len(linhas) else ""]:
                cand = re.sub(r"^\d+\s*[-:]\s*", "", cand or "")
                info = extrair_nome_cartao_ponto_info(f"NOME: {cand}")
                if info.get("nome"):
                    return {"nome": info["nome"], "nome_encontrado": True, "origem": "linha_ocr", "confianca": 0.78}
    return {"nome": "", "nome_encontrado": False, "origem": "nao_encontrado", "confianca": 0.0}


def extrair_competencia_cartao_ponto_por_regiao(resultado_ocr):
    texto = "\n".join([resultado_ocr.get("texto_topo", ""), resultado_ocr.get("texto_cabecalho_esquerdo", ""), resultado_ocr.get("texto_total", "")])
    return extrair_competencia_cartao_ponto_info(texto)


def extrair_marcacoes_cartao_ponto_por_regiao(resultado_ocr):
    return extrair_marcacoes_cartao_ponto("\n".join([resultado_ocr.get("texto_tabela", ""), resultado_ocr.get("texto_total", "")]))


def _ocr_regiao_tesseract(imagem, config):
    if imagem is None or getattr(imagem, "size", 0) == 0:
        return ""
    gray = cv2.cvtColor(imagem, cv2.COLOR_BGR2GRAY) if len(imagem.shape) == 3 else imagem
    # O render de 200 DPI pode gerar regiões com mais de 3 mil pixels. O
    # Tesseract fica desproporcionalmente lento nessas imagens; reduzir apenas
    # a cópia usada no OCR preserva o recorte original e a análise visual.
    # O cartão pequeno do 1537 perde detalhes do nome abaixo de ~2.000 px.
    # O limite de 2600 reduz páginas realmente gigantes sem degradar esse
    # cenário de escrita compacta.
    max_lado_ocr = 2600
    maior_lado = max(gray.shape[:2]) if gray.ndim >= 2 else 0
    if maior_lado > max_lado_ocr:
        escala = max_lado_ocr / float(maior_lado)
        gray = cv2.resize(
            gray,
            (max(1, int(gray.shape[1] * escala)), max(1, int(gray.shape[0] * escala))),
            interpolation=cv2.INTER_AREA,
        )
    return pytesseract.image_to_string(gray, lang="por", config=config) or ""


def ocr_cartao_por_regioes(recortes, layout, usar_htr=False):
    # A página inteira é sempre uma fonte de leitura. Os recortes são
    # auxiliares: evitam que um layout diferente seja perdido, mas não
    # substituem o contexto completo do cartão.
    pagina_inteira = recortes.get("pagina_inteira_recortada")
    # PP-OCRv5 é a leitura visual principal. O PaddleOCR 3.x usa o modelo
    # server explicitamente; o utilitário troca para mobile se o server não
    # puder ser carregado na máquina. Tesseract permanece como apoio local.
    texto_pagina_paddle = ""
    if pagina_inteira is not None and getattr(pagina_inteira, "size", 0) > 0:
        try:
            resultado_pagina_paddle = executar_paddleocr_imagem(pagina_inteira, lang="pt")
            texto_pagina_paddle = str(resultado_pagina_paddle.get("texto") or "").strip()
        except Exception:
            texto_pagina_paddle = ""
    texto_pagina_inteira = _ocr_regiao_tesseract(pagina_inteira, "--oem 1 --psm 11 -l por")
    texto_pagina_vl = ""
    if paddle_vl_habilitado() and len(texto_pagina_inteira.strip()) < 24:
        try:
            texto_pagina_vl = str(executar_paddle_vl_imagem(pagina_inteira, lang="pt").get("texto") or "").strip()
        except Exception:
            texto_pagina_vl = ""

    # Quando a página contém dois ou mais cartões, a leitura do conjunto pode
    # perder nomes pequenos. Releia somente as regiões detectadas, sem impor
    # um layout ou uma posição de nome. O limite evita OCR redundante em
    # páginas já bem reconhecidas.
    texto_regioes = []
    regioes_documento = recortes.get("regioes_documento") or []
    if regioes_documento and len(texto_pagina_inteira.strip()) < 80:
        for indice, regiao in enumerate(regioes_documento[:4], start=1):
            texto_regiao = _ocr_regiao_tesseract(regiao, "--oem 1 --psm 11 -l por")
            if texto_regiao.strip():
                texto_regioes.append(f"[REGIAO {indice}]\n{texto_regiao.strip()}")
    texto_regioes_completo = "\n".join(texto_regioes)

    # A página inteira vem primeiro. Os recortes abaixo só entram quando o
    # texto global é curto ou quando a primeira tentativa não produz nome.
    # Isso mantém modelos diferentes cobertos sem executar 8-10 Tesseracts
    # redundantes em todas as páginas.
    # O topo permanece uma leitura auxiliar fixa porque alguns modelos
    # imprimem o período apenas nessa faixa, mesmo quando a página inteira
    # contém bastante texto de tabela.
    texto_topo = _ocr_regiao_tesseract(recortes.get("topo"), "--oem 1 --psm 6 -l por")
    texto_ce = ""
    texto_fn = _ocr_regiao_tesseract(recortes.get("faixa_nome"), "--oem 1 --psm 6 -l por")
    texto_fn_esq = ""
    texto_fn_dir = ""
    texto_inicial_nome = "\n".join([texto_pagina_inteira, texto_pagina_vl, texto_regioes_completo, texto_topo, texto_fn])
    if not extrair_nome_cartao_ponto_info(texto_inicial_nome).get("nome"):
        texto_ce = _ocr_regiao_tesseract(recortes.get("cabecalho_esquerdo"), "--oem 1 --psm 6 -l por")
        texto_fn_esq = _ocr_regiao_tesseract(recortes.get("faixa_nome_esquerda"), "--oem 1 --psm 6 -l por")
        texto_fn_dir = _ocr_regiao_tesseract(recortes.get("faixa_nome_direita"), "--oem 1 --psm 6 -l por")
    texto_fn_paddle = ""
    nome_recorte = _escolher_recorte_nome(recortes)
    if nome_recorte is not None:
        try:
            paddle_nome = executar_paddleocr_imagem(nome_recorte, lang="pt")
            texto_fn_paddle = str(paddle_nome.get("texto") or "").strip()
        except Exception:
            texto_fn_paddle = ""
    htr_nome = {}
    nome_base_preliminar = construir_nome_consenso_cartao_ponto(
        nome_base="\n".join([texto_pagina_inteira, texto_regioes_completo, texto_topo, texto_ce, texto_fn, texto_fn_esq, texto_fn_dir]),
        nome_tesseract="\n".join([texto_fn, texto_fn_esq, texto_fn_dir]),
        nome_paddle=texto_fn_paddle,
        nome_htr="",
        nomes_esperados=None,
    )
    precisa_htr = bool(
        usar_htr
        and nome_recorte is not None
        and (
            not nome_base_preliminar.get("nome")
            or float(nome_base_preliminar.get("confianca") or 0.0) < 0.85
        )
    )
    if precisa_htr:
        try:
            htr_nome = extrair_nome_htr_cartao_ponto(nome_recorte)
        except Exception:
            htr_nome = {}
    texto_fn_htr = str(htr_nome.get("nome") or htr_nome.get("texto") or "").strip()
    base_header = "\n".join([
        texto_pagina_inteira,
        texto_pagina_vl,
        texto_regioes_completo,
        texto_topo,
        texto_ce,
        texto_fn,
        texto_fn_esq,
        texto_fn_dir,
    ]).strip()
    nome_info = construir_nome_consenso_cartao_ponto(
        nome_base=base_header,
        nome_tesseract=texto_fn,
        nome_paddle=texto_fn_paddle,
        nome_htr=texto_fn_htr,
        nomes_esperados=None,
    )
    # O consenso genérico recebe textos longos e pode descartar a linha
    # "matrícula - nome". Reaplica a extração estrutural sobre a página
    # inteira e preserva esse candidato quando ele tiver confiança alta.
    nome_codigo_info = extrair_nome_cartao_ponto_info(base_header)
    if nome_codigo_info.get("origem") == "codigo_nome" and float(nome_codigo_info.get("confianca") or 0.0) >= float(nome_info.get("confianca") or 0.0):
        nome_info = nome_codigo_info
    comp_info = extrair_competencia_cartao_ponto_info(base_header)

    if not nome_info.get("nome"):
        # Segunda passada mais agressiva somente quando nome está ausente.
        texto_fn_alt = _ocr_regiao_tesseract(recortes.get("faixa_nome"), "--oem 1 --psm 11 -l por")
        texto_fn_esq_alt = _ocr_regiao_tesseract(recortes.get("faixa_nome_esquerda"), "--oem 1 --psm 11 -l por")
        texto_fn_dir_alt = _ocr_regiao_tesseract(recortes.get("faixa_nome_direita"), "--oem 1 --psm 11 -l por")
        nome_info = construir_nome_consenso_cartao_ponto(
            nome_base="\n".join([base_header, texto_fn_alt, texto_fn_esq_alt, texto_fn_dir_alt]),
            nome_tesseract="\n".join([texto_fn_alt, texto_fn_esq_alt, texto_fn_dir_alt]),
            nome_paddle=texto_fn_paddle,
            nome_htr=texto_fn_htr,
            nomes_esperados=None,
        )

    # Alguns modelos têm o nome manuscrito fora da faixa prevista ou com
    # rotação/perspectiva diferente. Nesse caso, volta para a página inteira
    # já normalizada e tenta a leitura global antes de declarar o nome ausente.
    if not nome_info.get("nome"):
        nome_info_pagina = construir_nome_consenso_cartao_ponto(
            nome_base="\n".join([texto_pagina_inteira, texto_pagina_vl, texto_regioes_completo, texto_pagina_paddle]),
            nome_tesseract=texto_pagina_inteira,
            nome_paddle=texto_pagina_paddle,
            nome_htr="",
            nomes_esperados=None,
        )
        if nome_info_pagina.get("nome"):
            nome_info = nome_info_pagina

    texto_tabela = ""
    if not (nome_info.get("nome") and comp_info.get("competencia")) or layout in {"manual_frente", "manual_frente_verso", "manual_assinatura_diaria", "imagem_escaneada_generica", "desconhecido"}:
        texto_tabela = _ocr_regiao_tesseract(recortes.get("tabela"), "--oem 1 --psm 6 -l por")
    # A tabela pode ficar fora do recorte fixo em modelos diferentes. Tenta
    # primeiro a região e, junto dela, a página inteira normalizada para não
    # confundir "OCR não achou a célula" com ausência de batidas.
    marc_info = extrair_marcacoes_cartao_ponto(texto_tabela)
    if int(marc_info.get("qtd_horarios") or 0) < 2:
        marc_info = extrair_marcacoes_cartao_ponto("\n".join([texto_pagina_inteira, texto_pagina_vl, texto_regioes_completo, texto_tabela, texto_topo]))

    texto_rodape = ""
    texto_coluna_assinatura = ""
    if layout in {"manual_verso", "manual_assinatura_diaria"}:
        texto_coluna_assinatura = _ocr_regiao_tesseract(recortes.get("coluna_assinatura"), "--oem 1 --psm 6 -l por")
        texto_rodape = _ocr_regiao_tesseract(recortes.get("rodape"), "--oem 1 --psm 7 -l por")

    texto_total = "\n".join([base_header, texto_pagina_paddle, texto_tabela, texto_rodape]).strip()
    return {
        "texto_total": texto_total,
        "texto_topo": texto_topo,
        "texto_faixa_nome": "\n".join([texto_fn, texto_fn_esq, texto_fn_dir]).strip(),
        "texto_pagina_inteira": texto_pagina_inteira,
        "texto_pagina_vl": texto_pagina_vl,
        "texto_regioes_documento": texto_regioes_completo,
        "texto_pagina_paddle": texto_pagina_paddle,
        "texto_cabecalho_esquerdo": texto_ce,
        "texto_tabela": texto_tabela,
        "texto_coluna_assinatura": texto_coluna_assinatura,
        "texto_rodape": texto_rodape,
        "nome_info": nome_info,
        "nome_htr": texto_fn_htr,
        "nome_paddle": texto_fn_paddle,
        "diagnostico_htr": htr_nome.get("diagnostico", htr_modelo_info()),
        "competencia_info": comp_info,
        "marcacoes_info": marc_info,
        "metodos_usados": ["tesseract"]
        + (["paddleocr"] if (texto_fn_paddle or texto_pagina_paddle) else [])
        + (["paddleocr_vl"] if texto_pagina_vl else [])
        + (["htr_local"] if precisa_htr else [])
        + (["tesseract_pagina_inteira"] if texto_pagina_inteira else []),
        "htr_utilizado": bool(precisa_htr),
    }


def tem_marcacao_manual_na_regiao(imagem_regiao):
    if imagem_regiao is None or getattr(imagem_regiao, "size", 0) == 0:
        return False, 0.0
    gray = cv2.cvtColor(imagem_regiao, cv2.COLOR_BGR2GRAY) if len(imagem_regiao.shape) == 3 else imagem_regiao
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    th = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 12)
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (35, 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 35))
    linhas = cv2.morphologyEx(th, cv2.MORPH_OPEN, h_kernel) | cv2.morphologyEx(th, cv2.MORPH_OPEN, v_kernel)
    sem_linhas = cv2.bitwise_and(th, cv2.bitwise_not(linhas))
    densidade = float(np.count_nonzero(sem_linhas)) / float(max(1, sem_linhas.size))
    cnts, _ = cv2.findContours(sem_linhas, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    irreg = [c for c in cnts if 12 < cv2.contourArea(c) < 5000]
    score = min(1.0, (densidade * 9.0) + (len(irreg) / 35.0))
    return score >= 0.22, round(score, 4)


def detectar_assinatura_cartao_ponto_por_regiao(imagem_recortada, resultado_ocr=None):
    recortes = (resultado_ocr or {}).get("recortes") or gerar_recortes_cartao_ponto(imagem_recortada)
    coluna = recortes.get("coluna_assinatura")
    rodape = recortes.get("rodape")
    ok_col, conf_col, motivo_col = _heuristica_coluna_assinatura(coluna)
    print(f"[CARTAO] Rubrica coluna: {ok_col}")
    if ok_col:
        return {"assinatura": True, "assinatura_tipo": "rubrica", "assinatura_origem": "heuristica_coluna", "assinatura_confianca": round(conf_col, 4), "assinatura_zona": "coluna_assinatura", "assinatura_bbox": [], "motivo": motivo_col}
    score = pontuar_rubrica(cv2.cvtColor(rodape, cv2.COLOR_BGR2GRAY) if len(rodape.shape) == 3 else rodape)
    ok_rodape = score >= 55
    print(f"[CARTAO] Assinatura rodapé: {ok_rodape}")
    if ok_rodape:
        return {"assinatura": True, "assinatura_tipo": "assinatura_manual", "assinatura_origem": "opencv_rodape", "assinatura_confianca": round(min(0.95, score / 100.0), 4), "assinatura_zona": "rodape", "assinatura_bbox": [], "motivo": f"OpenCV rodape score={score}"}
    return {"assinatura": False, "assinatura_tipo": "ausente", "assinatura_origem": "nao_identificada", "assinatura_confianca": 0.0, "assinatura_zona": "desconhecida", "assinatura_bbox": [], "motivo": "Sem assinatura visual por região."}


def deve_chamar_ia_visual_cartao_ponto(resultado_local):
    return bool(
        not resultado_local.get("nome_colaborador")
        or not resultado_local.get("competencia")
        or resultado_local.get("assinatura_tipo") == "inconclusiva"
        or resultado_local.get("qualidade_ocr", 1.0) < 0.35
        or resultado_local.get("layout") == "generico"
    )


def fallback_ia_visual_cartao_ponto(recortes, resultado_local):
    return {
        "usado": False,
        "motivo": "IA visual não configurada.",
        "campos_corrigidos": [],
        "confianca": 0.0,
        "resultado": {},
    }


def mesclar_resultado_cartao_local_ia(resultado_local, resultado_ia):
    out = dict(resultado_local)
    fb = {"usado": False, "motivo": "", "campos_corrigidos": [], "confianca": 0.0}
    ia = (resultado_ia or {}).get("resultado", {})
    conf = float((resultado_ia or {}).get("confianca") or ia.get("confianca") or 0)
    if ia.get("nome") and not out.get("nome_colaborador"):
        out["nome_colaborador"] = ia["nome"]
        fb["campos_corrigidos"].append("nome")
    if ia.get("assinatura") and not out.get("assinatura") and conf >= 0.75:
        out["assinatura"] = True
        out["assinatura_tipo"] = ia.get("assinatura_tipo", "inconclusiva")
        out["assinatura_origem"] = "ia_fallback"
        fb["campos_corrigidos"].append("assinatura")
    fb["usado"] = bool(fb["campos_corrigidos"])
    fb["confianca"] = conf
    out["fallback_ia"] = fb
    return out


def _heuristica_coluna_assinatura(imagem_crop):
    if imagem_crop is None or imagem_crop.size == 0:
        return False, 0.0, "Sem imagem para heuristica da assinatura."
    gray = cv2.cvtColor(imagem_crop, cv2.COLOR_BGR2GRAY) if len(imagem_crop.shape) == 3 else imagem_crop
    h, w = gray.shape[:2]
    roi = gray[int(h * 0.2):h, int(w * 0.72):w]
    _, th = cv2.threshold(roi, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    cnts, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    validos = [c for c in cnts if 20 < cv2.contourArea(c) < 4000]
    ok = len(validos) >= 6
    return ok, min(0.75, len(validos) / 10.0), f"Contornos coluna assinatura: {len(validos)}"


def _get_yolo_models():
    global _YOLO_MODELS
    if _YOLO_MODELS is not None:
        return _YOLO_MODELS
    _YOLO_MODELS = []
    try:
        from ultralytics import YOLO
        for p in caminhos_modelos_yolo():
            try:
                _YOLO_MODELS.append(YOLO(str(p)))
            except Exception:
                continue
    except Exception:
        _YOLO_MODELS = []
    return _YOLO_MODELS


def _predict_yolo_crop(imagem, zona):
    modelos = _get_yolo_models()
    if not modelos or imagem is None or getattr(imagem, "size", 0) == 0:
        return None
    classes_ok = {"assinatura", "rubrica", "assinatura_digital_visual"}
    best = None
    for m in modelos:
        try:
            res = m.predict(source=imagem, conf=0.25, verbose=False)
            for r in (res or []):
                boxes = getattr(r, "boxes", None)
                if boxes is None:
                    continue
                names = getattr(r, "names", {}) or {}
                for b in boxes:
                    cls = int(float(b.cls[0])) if getattr(b, "cls", None) is not None else -1
                    conf = float(b.conf[0]) if getattr(b, "conf", None) is not None else 0.0
                    nome = str(names.get(cls, cls)).lower()
                    if nome not in classes_ok:
                        continue
                    if (best is None) or (conf > best["assinatura_confianca"]):
                        tipo = "rubrica" if nome == "rubrica" else ("assinatura_digital" if nome == "assinatura_digital_visual" else "assinatura_manual")
                        xyxy = b.xyxy[0].tolist() if getattr(b, "xyxy", None) is not None else []
                        best = {
                            "assinatura": True,
                            "assinatura_tipo": tipo,
                            "assinatura_origem": f"yolo_{zona}",
                            "assinatura_confianca": conf,
                            "assinatura_zona": zona,
                            "bbox": [float(v) for v in xyxy] if xyxy else [],
                        }
        except Exception:
            continue
    return best


def detectar_assinatura_rapida(imagem_recortada, recortes, texto_pagina, layout):
    tn = _norm(texto_pagina)
    if layout == "log_assinatura_digital" or ("ASSINATURA DE:" in tn and "ASSINADO EM:" in tn):
        return {"assinatura": True, "assinatura_tipo": "assinatura_digital", "assinatura_origem": "texto_nativo_log", "assinatura_confianca": 0.99, "assinatura_zona": "texto_digital", "bbox": []}

    ordem = []
    if layout == "manual_assinatura_diaria":
        ordem = ["coluna_assinatura"]
    elif layout == "manual_verso" or "ASSINATURA DO EMPREGADO" in tn:
        ordem = ["rodape"]
    else:
        ordem = ["rodape", "coluna_assinatura"]

    for zona in ordem:
        img = recortes.get(zona)
        manual, score = tem_marcacao_manual_na_regiao(img)
        if manual:
            return {
                "assinatura": True,
                "assinatura_tipo": "rubrica" if zona == "coluna_assinatura" else "assinatura_manual",
                "assinatura_origem": f"heuristica_{zona}",
                "assinatura_confianca": score,
                "assinatura_zona": zona,
                "bbox": [],
            }
        pred = _predict_yolo_crop(img, zona)
        if pred:
            return pred
        if zona == "rodape":
            score_cv = pontuar_rubrica(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img)
            if score_cv >= 55:
                return {
                    "assinatura": True,
                    "assinatura_tipo": "assinatura_manual",
                    "assinatura_origem": "opencv_rodape",
                    "assinatura_confianca": round(min(0.95, score_cv / 100.0), 4),
                    "assinatura_zona": "rodape",
                    "bbox": [],
                }

    pred_full = _predict_yolo_crop(imagem_recortada, "pagina_inteira")
    if pred_full:
        return pred_full
    return {"assinatura": False, "assinatura_tipo": "ausente", "assinatura_origem": "nao_identificada", "assinatura_confianca": 0.0, "assinatura_zona": "desconhecida", "bbox": []}


def detectar_assinatura_cartao_ponto(layout, texto_pagina, pagina_num, deteccoes_yolo_pagina, imagem_crop):
    tn = _norm(texto_pagina)
    if all(k in tn for k in ["ASSINATURA DE:", "ASSINADO EM:"]) or "DOCUMENTO ASSINADO DIGITALMENTE" in tn:
        return {"assinatura": True, "assinatura_tipo": "assinatura_digital", "assinatura_origem": "texto_digital", "assinatura_confianca": 0.95, "assinatura_bbox": [], "assinatura_zona": "desconhecida", "assinatura_pagina": pagina_num, "assinatura_motivo": "Log/assinatura digital textual identificado."}

    classes_ok = {"assinatura", "rubrica", "campo_assinatura", "campo_assinatura_vazio", "assinatura_digital_visual"}
    cand = [d for d in (deteccoes_yolo_pagina or []) if d.get("pagina") == pagina_num and str(d.get("classe_nome", "")).lower() in classes_ok and str(d.get("classe_nome", "")).lower() != "campo_assinatura_vazio"]
    if cand:
        best = max(cand, key=lambda x: float(x.get("confianca") or 0))
        c = str(best.get("classe_nome", "")).lower()
        tipo = "rubrica" if c == "rubrica" else ("assinatura_digital" if c == "assinatura_digital_visual" else "assinatura_manual")
        return {"assinatura": True, "assinatura_tipo": tipo, "assinatura_origem": "yolo", "assinatura_confianca": float(best.get("confianca") or 0), "assinatura_bbox": best.get("bbox") or [], "assinatura_zona": best.get("zona_vertical") or "desconhecida", "assinatura_pagina": pagina_num, "assinatura_motivo": f"YOLO detectou '{c}'."}

    if layout == "tabela_com_assinatura_diaria":
        ok, conf, motivo = _heuristica_coluna_assinatura(imagem_crop)
        if ok:
            return {"assinatura": True, "assinatura_tipo": "rubrica", "assinatura_origem": "heuristica_visual", "assinatura_confianca": round(conf, 4), "assinatura_bbox": [], "assinatura_zona": "coluna_assinatura", "assinatura_pagina": pagina_num, "assinatura_motivo": motivo}

    score_cv = pontuar_rubrica(cv2.cvtColor(imagem_crop, cv2.COLOR_BGR2GRAY) if len(imagem_crop.shape) == 3 else imagem_crop)
    if score_cv >= 55:
        return {"assinatura": True, "assinatura_tipo": "assinatura_manual", "assinatura_origem": "opencv", "assinatura_confianca": round(min(0.95, score_cv / 100.0), 4), "assinatura_bbox": [], "assinatura_zona": "rodape", "assinatura_pagina": pagina_num, "assinatura_motivo": f"Rubrica detectada por OpenCV (score={score_cv})."}

    if any(k in tn for k in FECHAMENTO_TOKENS):
        return {"assinatura": False, "assinatura_tipo": "inconclusiva", "assinatura_origem": "nao_identificada", "assinatura_confianca": 0.15, "assinatura_bbox": [], "assinatura_zona": "rodape", "assinatura_pagina": pagina_num, "assinatura_motivo": "Campo/termo de assinatura presente sem evidencia visual conclusiva."}

    return {"assinatura": False, "assinatura_tipo": "ausente", "assinatura_origem": "nao_identificada", "assinatura_confianca": 0.0, "assinatura_bbox": [], "assinatura_zona": "desconhecida", "assinatura_pagina": None, "assinatura_motivo": "Sem evidencia de assinatura/rubrica."}


def agrupar_paginas_cartao_ponto(resultados_paginas):
    return consolidar_frente_verso(resultados_paginas)


def consolidar_frente_verso(resultados_paginas):
    grupos = []
    i = 0
    while i < len(resultados_paginas):
        atual = dict(resultados_paginas[i])
        atual["paginas_grupo"] = [atual["pagina"]]
        if i + 1 < len(resultados_paginas):
            prox = resultados_paginas[i + 1]
            prox_t = _norm(prox.get("texto_pagina", ""))
            frente = bool(atual.get("nome_colaborador")) and bool(atual.get("competencia")) and bool(atual.get("qtd_horarios", 0) >= 8)
            prox_tem_nome = bool(prox.get("nome_colaborador"))
            nome_atual = _norm(atual.get("nome_colaborador", ""))
            nome_prox = _norm(prox.get("nome_colaborador", ""))
            nome_similar = bool(nome_atual and nome_prox and (fuzz.ratio(nome_atual, nome_prox) >= 80))
            prox_ass = bool(prox.get("assinatura")) or any(k in prox_t for k in FECHAMENTO_TOKENS) or ("LOG DE ASSINATURA" in prox_t)
            cond_frente_verso = frente and (not prox_tem_nome) and prox_ass
            cond_log_digital = ("ASSINATURA DE:" in prox_t and "ASSINADO EM:" in prox_t and (nome_similar or (not nome_prox)))
            if cond_frente_verso or cond_log_digital:
                atual["paginas_grupo"].append(prox["pagina"])
                atual["assinatura"] = bool(prox.get("assinatura"))
                atual["assinatura_tipo"] = prox.get("assinatura_tipo") or atual.get("assinatura_tipo")
                atual["assinatura_origem"] = prox.get("assinatura_origem") or atual.get("assinatura_origem")
                atual["assinatura_confianca"] = max(float(atual.get("assinatura_confianca") or 0), float(prox.get("assinatura_confianca") or 0))
                atual["assinatura_bbox"] = prox.get("assinatura_bbox") or atual.get("assinatura_bbox")
                atual["assinatura_motivo"] = prox.get("assinatura_motivo") or atual.get("assinatura_motivo")
                atual["assinatura_pagina"] = prox.get("assinatura_pagina") or prox.get("pagina")
                atual["assinatura_zona"] = prox.get("assinatura_zona") or atual.get("assinatura_zona")
                atual["qtd_horarios"] = int(atual.get("qtd_horarios") or 0) + int(prox.get("qtd_horarios") or 0)
                atual["marcacoes_encontradas"] = bool(atual["qtd_horarios"] >= 8)
                if not atual.get("periodo_inicio") and prox.get("periodo_inicio"):
                    atual["periodo_inicio"] = prox.get("periodo_inicio")
                if not atual.get("periodo_fim") and prox.get("periodo_fim"):
                    atual["periodo_fim"] = prox.get("periodo_fim")
                i += 1
        grupos.append(atual)
        i += 1
    return grupos


def consolidar_colaboradores_cartao_ponto(resultados_paginas):
    consolidados = []
    for grupo in agrupar_paginas_cartao_ponto(resultados_paginas):
        nome = grupo.get("nome_colaborador") or "Colaborador sem nome"
        competencia = grupo.get("competencia") or ""
        marcacoes = bool(grupo.get("marcacoes_encontradas"))
        assinatura = bool(grupo.get("assinatura"))
        score = (25 if nome != "Colaborador sem nome" else 0) + (25 if competencia else 0) + (25 if marcacoes else 0) + (25 if assinatura else 0)
        if score >= 80:
            status = "OK"
        elif score >= 50:
            status = "INCONCLUSIVO"
        else:
            status = "FALTANDO"
        if nome == "Colaborador sem nome" and status == "OK":
            status = "INCONCLUSIVO"
        motivos = []
        if nome == "Colaborador sem nome":
            motivos.append("Nome não encontrado")
        if not competencia:
            motivos.append("Competência não encontrada")
        if not marcacoes:
            motivos.append("Marcações não encontradas")
        if not assinatura:
            motivos.append("Assinatura/rubrica ausente")
        consolidados.append({
            "nome": nome,
            "paginas": grupo.get("paginas_grupo") or [grupo.get("pagina")],
            "competencia": competencia,
            "periodo_inicio": grupo.get("periodo_inicio", ""),
            "periodo_fim": grupo.get("periodo_fim", ""),
            "marcacoes_encontradas": marcacoes,
            "qtd_horarios": int(grupo.get("qtd_horarios") or 0),
            "assinatura": assinatura,
            "assinatura_tipo": grupo.get("assinatura_tipo") or "ausente",
            "assinatura_origem": grupo.get("assinatura_origem") or "nao_identificada",
            "assinatura_pagina": grupo.get("assinatura_pagina"),
            "assinatura_zona": grupo.get("assinatura_zona", "desconhecida"),
            "status": status,
            "motivos": motivos,
            "avisos": list(grupo.get("avisos", [])),
        })
    return consolidados


def _render_page_bgr(page, dpi=300):
    pix = page.get_pixmap(matrix=fitz.Matrix(dpi / 72.0, dpi / 72.0), alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:
        arr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
    else:
        arr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    return arr


def _ocr_crop(imagem):
    gray = cv2.cvtColor(imagem, cv2.COLOR_BGR2GRAY)
    txt1 = pytesseract.image_to_string(cv2.convertScaleAbs(gray, alpha=1.2, beta=8), lang="por", config="--oem 3 --psm 6")
    if len(txt1.strip()) >= 70:
        return txt1
    thr = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 12)
    return pytesseract.image_to_string(thr, lang="por", config="--oem 3 --psm 6")


def extrair_ocr_cartao_ponto_pagina(imagem_pagina, pagina_numero):
    h, w = imagem_pagina.shape[:2]
    topo = [0, 0, w, int(h * 0.28)]
    tabela = [0, int(h * 0.22), w, int(h * 0.78)]
    rodape = [0, int(h * 0.72), w, h]
    col_ass = [int(w * 0.72), int(h * 0.2), w, h]

    print(f"[CARTAO][P{pagina_numero}] Recorte documento: aplicado")
    print(f"[CARTAO][P{pagina_numero}] PaddleOCR: {'disponível' if paddle_disponivel() else 'indisponível'}")

    full = executar_paddleocr_imagem(imagem_pagina, lang="pt")
    top = executar_paddleocr_regiao(imagem_pagina, topo, lang="pt")
    mid = executar_paddleocr_regiao(imagem_pagina, tabela, lang="pt")
    bot = executar_paddleocr_regiao(imagem_pagina, rodape, lang="pt")
    col = executar_paddleocr_regiao(imagem_pagina, col_ass, lang="pt")

    texto_full = full.get("texto", "")
    metodos = []
    if full.get("qualidade", 0) > 0:
        metodos.append("paddleocr")
    if not texto_full or len(texto_full) < 80:
        print(f"[CARTAO][P{pagina_numero}] Tesseract: usado como fallback")
        texto_full = _ocr_crop(imagem_pagina)
        metodos.append("tesseract")

    linhas = []
    for bloco in [full, top, mid, bot, col]:
        linhas.extend(bloco.get("linhas", []))

    return {
        "pagina": pagina_numero,
        "texto_total": texto_full or "",
        "texto_topo": top.get("texto", ""),
        "texto_tabela": mid.get("texto", ""),
        "texto_rodape": bot.get("texto", ""),
        "linhas_ocr": linhas,
        "metodos_usados": sorted(set(metodos)) or ["tesseract"],
        "qualidade": max(full.get("qualidade", 0.0), min(1.0, len(texto_full) / 1200.0)),
    }


def processar_paginas_cartao_ponto_layout(caminho_pdf, deteccoes_yolo=None, nomes_esperados=None, paginas_texto=None, render_imagem=True, paginas_assinatura_alvo=None, usar_htr=True):
    mapa_texto = {int(p.get("pagina")): str(p.get("texto", "") or "") for p in (paginas_texto or []) if p.get("pagina")}
    paginas_assinatura_alvo_set = {
        int(x) for x in (paginas_assinatura_alvo or []) if str(x).strip().isdigit() and int(x) > 0
    }
    total_paginas = 0
    with fitz.open(caminho_pdf) as doc_count:
        total_paginas = len(doc_count)

    def _nome_baixa_qualidade(nome_info_local):
        nome = str((nome_info_local or {}).get("nome") or "")
        if not nome.strip():
            return True
        letras = sum(ch.isalpha() for ch in nome)
        ratio = letras / max(1, len(nome))
        conf = float((nome_info_local or {}).get("confianca") or 0.0)
        if conf < 0.8:
            return True
        if ratio < 0.70:
            return True
        if "CAMSCANNER" in nome.upper() or "DIGITALIZADO" in nome.upper():
            return True
        nome_norm = _norm(nome)
        bloqueios = ["N ORDEM", "Nº ORDEM", "CNPJ", "CTPS", "ATIVIDADE ECONOMICA", "QUINZENA", "SALARIO", "HORAS"]
        if any(b in nome_norm for b in bloqueios):
            return True
        clean_ratio = sum(ch.isalpha() or ch.isspace() or ch in "-'" for ch in nome) / max(1, len(nome))
        if clean_ratio < 0.88:
            return True
        return False

    def _processar_pagina(idx):
        t0 = time.perf_counter()
        cache_key = _cache_key(caminho_pdf, idx, dpi=200, tipo_recorte="pagina")
        item_cache = _cache_load(cache_key, "resultado")
        if item_cache:
            item_cache.setdefault("performance", {})
            item_cache["performance"]["cache_usado"] = True
            return item_cache

        with fitz.open(caminho_pdf) as doc_local:
            page = doc_local[idx - 1]
            diag = diagnosticar_pagina_cartao(page, idx - 1)
            texto_base = (mapa_texto.get(idx) or diag.get("texto_nativo") or "").strip()
            pix_modelo = page.get_pixmap(matrix=fitz.Matrix(0.22, 0.22), alpha=False)
            arr_modelo = np.frombuffer(pix_modelo.samples, dtype=np.uint8).reshape(pix_modelo.height, pix_modelo.width, pix_modelo.n)
            gray_modelo = cv2.cvtColor(arr_modelo, cv2.COLOR_RGB2GRAY) if pix_modelo.n >= 3 else arr_modelo
            densidade_tinta = float((gray_modelo < 210).mean()) if gray_modelo.size else 0.0
            modelo_info = identificar_modelo_cartao_ponto(
                texto_base,
                {
                    "total_paginas": total_paginas,
                    "orientacao": "paisagem" if page.rect.width > page.rect.height else "retrato",
                    "densidade_tinta": densidade_tinta,
                },
            )
            layout = classificar_layout_cartao_ponto(texto_base)
            if layout == "desconhecido" and modelo_info.get("reconhecido"):
                layout = modelo_info.get("layout_base") or layout

            t_texto = time.perf_counter()
            print(f"[CARTAO][P{idx}] texto_nativo: {t_texto - t0:.2f}s")
            print(f"[CARTAO][P{idx}] layout: {layout}")

            nome_info = {"nome": "", "confianca": 0.0, "origem": "nao_encontrado", "ancora_usada": ""}
            comp_info = {"competencia": "", "periodo_inicio": "", "periodo_fim": "", "avisos": [], "confianca": 0.0, "origem": "nao_identificada"}
            marc = {
                "marcacoes_encontradas": False,
                "marcacoes_visuais_identificadas": False,
                "marcacoes_leitura_revisar": False,
                "qtd_horarios": 0,
                "horarios": [],
                "horarios_corrigidos": [],
                "confianca": 0.0,
            }
            ass = {"assinatura": False, "assinatura_tipo": "ausente", "assinatura_origem": "nao_identificada", "assinatura_confianca": 0.0, "assinatura_zona": "desconhecida", "bbox": []}
            texto_topo = ""
            texto_tabela = ""
            texto_rodape = ""
            texto_coluna_assinatura = ""
            ocr = {}
            usou_ocr = False
            usou_yolo = False
            usou_opencv = False
            dpi_usado = 0
            imagem_pagina_normalizada = None
            analise_celulas = None
            # O caminho de texto nativo não cria recortes de OCR, mas ainda
            # pode precisar do fallback visual da tabela.
            recortes = {}

            campos_txt = extrair_campos_texto_nativo_cartao(texto_base, layout)
            pagina_alvo_assinatura = idx in paginas_assinatura_alvo_set
            layout_forca_visual = layout in {"manual_verso", "manual_assinatura_diaria", "manual_frente_verso", "imagem_escaneada_generica"}
            # Mesmo com texto nativo, força visão computacional nas páginas-alvo de assinatura
            # e nos layouts de verso para não perder assinatura na segunda folha.
            pode_pular_ocr = (not diag.get("precisa_ocr")) and (not pagina_alvo_assinatura) and (not layout_forca_visual)
            if pode_pular_ocr or layout in {"log_assinatura_digital", "cartao_digital_texto_nativo"}:
                nome_info = campos_txt["nome_info"]
                comp_info = campos_txt["competencia_info"]
                marc = campos_txt["marcacoes_info"]
                ass = campos_txt["assinatura_info"]
                print(f"[CARTAO][P{idx}] OCR pulado: texto nativo suficiente")
            else:
                t_render = time.perf_counter()
                dpi_usado = 200
                img = renderizar_pagina_fitz(page, dpi=dpi_usado)
                imagem_pagina_normalizada = img
                print(f"[CARTAO][P{idx}] render_fitz_200dpi: {time.perf_counter() - t_render:.2f}s")

                t_crop = time.perf_counter()
                recorte = recortar_area_util_documento(img)
                imagem_recortada = recorte["imagem"]
                recortes = gerar_recortes_cartao_ponto(
                    imagem_recortada,
                    regioes=recorte.get("regioes_locais") or recorte.get("regioes"),
                )
                print(f"[CARTAO][P{idx}] recorte_area_util: {time.perf_counter() - t_crop:.2f}s regioes={recorte.get('qtd_regioes', 0)} bbox={recorte.get('bbox')}")

                t_ocr = time.perf_counter()
                ocr = ocr_cartao_por_regioes(recortes, layout, usar_htr=usar_htr)
                usou_ocr = True
                nome_info = ocr.get("nome_info") or nome_info
                # Quando o PDF possui texto nativo, ele é mais confiável para
                # competência do que o OCR visual. O OCR costuma capturar o
                # mês da admissão (ex.: 02/2026 em 19/02/2026) como se fosse
                # o mês do cartão. Só usar a competência visual se a nativa
                # não tiver encontrado uma competência.
                comp_info_ocr = ocr.get("competencia_info") or {}
                if not (comp_info or {}).get("competencia"):
                    comp_info = comp_info_ocr or comp_info
                marc_native = extrair_marcacoes_cartao_ponto(texto_base)
                marc_ocr = ocr.get("marcacoes_info") or {}
                marc = combinar_marcacoes_cartao_ponto(marc_native, marc_ocr)
                texto_topo = ocr.get("texto_topo") or ""
                texto_tabela = ocr.get("texto_tabela") or ""
                texto_rodape = ocr.get("texto_rodape") or ""
                texto_coluna_assinatura = ocr.get("texto_coluna_assinatura") or ""
                texto_base = (texto_base + "\n" + (ocr.get("texto_total") or "")).strip()
                print(f"[CARTAO][P{idx}] ocr_regioes: {time.perf_counter() - t_ocr:.2f}s")
                print(f"[CARTAO][P{idx}] fallback TrOCR utilizado: {'sim' if ocr.get('htr_utilizado') else 'nao'}")
                print(f"[CARTAO][P{idx}] nome bruto: {nome_info.get('nome') or '-'}")
                print(f"[CARTAO][P{idx}] nome escolhido: {nome_info.get('nome') or '-'} origem={nome_info.get('origem') or '-'} confianca={float(nome_info.get('confianca') or 0.0):.2f}")
                print(f"[CARTAO][P{idx}] competencia: {comp_info.get('competencia') or '-'} origem={comp_info.get('origem') or '-'}")

                if _nome_baixa_qualidade(nome_info) and dpi_usado == 200:
                    t_hq = time.perf_counter()
                    dpi_usado = 300
                    topo_hq = renderizar_pagina_fitz(page, dpi=300)
                    topo_crop = gerar_recortes_cartao_ponto(recortar_area_util_documento(topo_hq)["imagem"]).get("topo")
                    texto_topo_hq = _ocr_regiao_tesseract(topo_crop, "--oem 1 --psm 6 -l por")
                    nome_retry = extrair_nome_cartao_ponto_info(texto_topo_hq)
                    if nome_retry.get("nome"):
                        nome_info = nome_retry
                    # Um falso positivo não pode seguir como colaborador. Ao
                    # esgotar a leitura local, preservamos o nome vazio para
                    # que o serviço reprove ou aplique o fallback autorizado.
                    if _nome_baixa_qualidade(nome_info):
                        nome_info = {"nome": "", "confianca": 0.0, "origem": "nao_encontrado", "ancora_usada": ""}
                    print(f"[CARTAO][P{idx}] retry_topo_300dpi: {time.perf_counter() - t_hq:.2f}s")

                t_ass = time.perf_counter()
                ass = detectar_assinatura_rapida(imagem_recortada, recortes, texto_base, layout)
                usou_yolo = str(ass.get("assinatura_origem", "")).startswith("yolo_")
                usou_opencv = "opencv" in str(ass.get("assinatura_origem", "")) or "heuristica" in str(ass.get("assinatura_origem", ""))
                print(f"[CARTAO][P{idx}] assinatura_regiao: {time.perf_counter() - t_ass:.2f}s")

            # Mesmo quando o OCR nativo foi suficiente para o nome/competência,
            # a grade visual precisa ser renderizada para contar as células.
            # Isso evita que cartões com texto parcialmente pesquisável pulem
            # justamente a leitura detalhada solicitada.
            if imagem_pagina_normalizada is None and layout != "log_assinatura_digital":
                try:
                    dpi_usado = max(200, int(dpi_usado or 0))
                    imagem_pagina_normalizada = renderizar_pagina_fitz(page, dpi=dpi_usado)
                except Exception as exc:
                    print(f"[CARTAO][P{idx}] falha ao renderizar grade visual: {exc}")

            # Para o formulário manual, a unidade correta de conferência é o
            # dia com as quatro células principais preenchidas. Os horários
            # distintos continuam em marcacoes_info para auditoria, mas não
            # são usados como quantidade de marcações.
            if imagem_pagina_normalizada is not None:
                contagem_linhas = contar_dias_com_marcacao_completa_cartao_ponto(page, imagem_pagina_normalizada)
                qtd_completas = int(contagem_linhas.get("qtd_marcacoes_completas") or 0)
                if qtd_completas:
                    marc["qtd_horarios_distintos"] = int(marc.get("qtd_horarios") or 0)
                    marc["qtd_marcacoes_completas"] = qtd_completas
                    marc["dias_completos"] = contagem_linhas.get("dias_completos") or []
                    marc["qtd_horarios"] = qtd_completas
                    marc["confianca"] = max(float(marc.get("confianca") or 0.0), min(1.0, qtd_completas / 21.0))
                    marc["marcacoes_encontradas"] = True

                # Leitura independente da grade: detecta os dois blocos,
                # retifica a perspectiva, divide as células e mede cada
                # horário individualmente. A métrica principal acima continua
                # sendo o dia completo para manter compatibilidade com as
                # regras existentes; esta análise fornece a auditoria fina.
                try:
                    analise_adaptativa = analisar_marcacoes_adaptativas(imagem_pagina_normalizada)
                    if analise_adaptativa.get("disponivel") and float(analise_adaptativa.get("confianca") or 0.0) >= 0.55:
                        analise_celulas = analise_adaptativa
                        print(
                            f"[CARTAO][P{idx}] grade_adaptativa: "
                            f"tabelas={len(analise_adaptativa.get('tabelas') or [])} "
                            f"colunas={sorted({int(t.get('quantidade_colunas_horario') or 0) for t in (analise_adaptativa.get('tabelas') or [])})} "
                            f"marcacoes={int(analise_adaptativa.get('qtd_marcacoes_individuais') or 0)}"
                        )
                    else:
                        # Compatibilidade com o analisador histórico do
                        # formulário de duas quinzenas, usado quando a grade
                        # adaptativa não encontra geometria confiável.
                        analise_celulas = analisar_marcacoes_por_celulas(imagem_pagina_normalizada)
                except Exception as exc:
                    analise_celulas = {"disponivel": False, "motivo": f"falha na análise visual: {exc}"}
                if analise_celulas.get("disponivel"):
                    marc["analise_celulas"] = analise_celulas
                    qtd_visuais = int(analise_celulas.get("qtd_marcacoes_individuais") or 0)
                    marc["qtd_marcacoes_individuais"] = qtd_visuais
                    marc["qtd_dias_completos_imagem"] = int(analise_celulas.get("qtd_dias_completos") or 0)
                    marc["dias_completos_imagem"] = analise_celulas.get("dias_completos") or []
                    marc["dias_incompletos"] = analise_celulas.get("dias_incompletos") or []
                    marc["dias_repouso"] = analise_celulas.get("dias_repouso") or []
                    marc["confianca_celulas"] = float(analise_celulas.get("confianca") or 0.0)
                    if qtd_visuais > 0:
                        # A presença de tinta nas células é uma evidência de
                        # marcação mesmo quando nenhum horário foi convertido
                        # com segurança pelo OCR.
                        marc["marcacoes_visuais_identificadas"] = True
                        horarios_lidos = int(marc.get("qtd_horarios_distintos") or 0)
                        if not horarios_lidos:
                            horarios_lidos = len(marc.get("horarios") or [])
                        marc["marcacoes_encontradas"] = True
                        marc["marcacoes_leitura_revisar"] = bool(
                            horarios_lidos <= 0 or horarios_lidos < qtd_visuais
                        )
                    # Em modelos nos quais a leitura nativa falha, o contador
                    # de dias completos da grade é o fallback seguro.
                    if not qtd_completas and float(analise_celulas.get("confianca") or 0.0) >= 0.75:
                        qtd_imagem = int(analise_celulas.get("qtd_dias_completos") or 0)
                        marc["qtd_marcacoes_completas"] = qtd_imagem
                        marc["dias_completos"] = analise_celulas.get("dias_completos") or []
                        marc["qtd_horarios"] = qtd_imagem
                        marc["confianca"] = max(float(marc.get("confianca") or 0.0), float(analise_celulas.get("confianca") or 0.0))
                        marc["marcacoes_encontradas"] = bool(qtd_imagem)
                    # A grade pode ser localizada mesmo quando nenhuma célula
                    # foi classificada. Procura tinta fora das linhas para
                    # distinguir "preenchido, revisar" de "sem marcações".
                    if qtd_visuais <= 0:
                        tabela_visual = (recortes or {}).get("tabela")
                        if tabela_visual is None:
                            try:
                                imagem_area = recortar_area_util_documento(imagem_pagina_normalizada)["imagem"]
                                recortes = gerar_recortes_cartao_ponto(imagem_area)
                                tabela_visual = recortes.get("tabela")
                            except Exception:
                                tabela_visual = None
                        tem_tinta, confianca_tinta = tem_marcacao_manual_na_regiao(tabela_visual)
                        if tem_tinta:
                            marc["marcacoes_visuais_identificadas"] = True
                            marc["marcacoes_leitura_revisar"] = True
                            marc["marcacoes_encontradas"] = True
                            marc["confianca_visual"] = float(confianca_tinta or 0.0)
                else:
                    # Se a grade automática não fechou, ainda procura tinta na
                    # região da tabela. Isso evita classificar um cartão
                    # preenchido como "sem marcações" só porque as células não
                    # foram separadas com segurança.
                    tabela_visual = (recortes or {}).get("tabela")
                    if tabela_visual is None:
                        try:
                            imagem_area = recortar_area_util_documento(imagem_pagina_normalizada)["imagem"]
                            recortes = gerar_recortes_cartao_ponto(imagem_area)
                            tabela_visual = recortes.get("tabela")
                        except Exception:
                            tabela_visual = None
                    tem_tinta, confianca_tinta = tem_marcacao_manual_na_regiao(tabela_visual)
                    if tem_tinta:
                        marc["marcacoes_visuais_identificadas"] = True
                        marc["marcacoes_leitura_revisar"] = True
                        marc["marcacoes_encontradas"] = True
                        marc["confianca_visual"] = float(confianca_tinta or 0.0)

            item = {
                "pagina": idx,
                "layout": layout,
                "modelo_id": modelo_info.get("modelo_id"),
                "modelo_nome": modelo_info.get("modelo_nome"),
                "modelo_confianca": modelo_info.get("confianca"),
                "modelo_evidencias": modelo_info.get("evidencias", []),
                "nome_colaborador": nome_info.get("nome", ""),
                "nome_info": nome_info,
                "nome_htr": ocr.get("nome_htr", ""),
                "nome_paddle": ocr.get("nome_paddle", ""),
                "nome_evidencias": nome_info.get("evidencias", []),
                "competencia": comp_info.get("competencia", ""),
                "periodo_inicio": comp_info.get("periodo_inicio", ""),
                "periodo_fim": comp_info.get("periodo_fim", ""),
                "competencia_info": comp_info,
                "marcacoes_encontradas": bool(marc.get("marcacoes_encontradas")),
                "marcacoes_visuais_identificadas": bool(marc.get("marcacoes_visuais_identificadas")),
                "marcacoes_leitura_revisar": bool(marc.get("marcacoes_leitura_revisar")),
                "qtd_horarios": int(marc.get("qtd_horarios") or 0),
                "qtd_marcacoes_individuais": int(marc.get("qtd_marcacoes_individuais") or 0),
                "qtd_dias_completos": int(marc.get("qtd_dias_completos_imagem") or marc.get("qtd_marcacoes_completas") or 0),
                "dias_incompletos": marc.get("dias_incompletos") or [],
                "dias_repouso": marc.get("dias_repouso") or [],
                "marcacoes_detalhadas": analise_celulas if analise_celulas and analise_celulas.get("disponivel") else None,
                "marcacoes_info": marc,
                "assinatura": bool(ass.get("assinatura")),
                "assinatura_tipo": ass.get("assinatura_tipo", "ausente"),
                "assinatura_origem": ass.get("assinatura_origem", "nao_identificada"),
                "assinatura_confianca": float(ass.get("assinatura_confianca") or 0.0),
                "assinatura_bbox": ass.get("bbox", ass.get("assinatura_bbox", [])),
                "assinatura_zona": ass.get("assinatura_zona", "desconhecida"),
                "assinatura_pagina": idx if ass.get("assinatura") else None,
                "assinatura_motivo": ass.get("motivo", ""),
                "motivos": [],
                "avisos": list(comp_info.get("avisos", [])),
                "texto_pagina": texto_base,
                "texto_topo": texto_topo,
                "texto_tabela": texto_tabela,
                "texto_rodape": texto_rodape,
                "texto_coluna_assinatura": texto_coluna_assinatura,
                "metodos_ocr": list(ocr.get("metodos_usados") or (["texto_nativo"] if not usou_ocr else [])),
                "qualidade_ocr": float(marc.get("confianca") or 0.0) if usou_ocr else 1.0,
                "performance": {
                    "tempo_total_seg": round(time.perf_counter() - t0, 3),
                    "usou_texto_nativo": bool(diag.get("tem_texto_nativo")),
                    "usou_ocr": usou_ocr,
                    "usou_yolo": usou_yolo,
                    "usou_opencv": usou_opencv,
                    "dpi": dpi_usado or 150,
                    "cache_usado": False,
                },
            }
            print(f"[CARTAO][P{idx}] total: {item['performance']['tempo_total_seg']:.2f}s")
            _cache_save(cache_key, "resultado", item)
            return item

    max_workers = min(4, os.cpu_count() or 2)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        resultados = list(executor.map(_processar_pagina, range(1, total_paginas + 1)))
    resultados = sorted(resultados, key=lambda x: int(x.get("pagina") or 0))
    return resultados
