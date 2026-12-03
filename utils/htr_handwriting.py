import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image
from rapidfuzz import fuzz

_HTR_MODEL = None
_HTR_PROCESSOR = None
_HTR_DEVICE = None

# O Base passa a ser o HTR principal do cartão ponto. O Small continua
# disponível como fallback explícito para máquinas que não consigam carregar
# o modelo maior em CPU/RAM.
MODEL_DEFAULT = "microsoft/trocr-base-handwritten"
MODEL_FALLBACK = "microsoft/trocr-small-handwritten"


def _nome_modelo_configurado() -> str:
    return os.getenv("CARTAO_PONTO_HTR_MODEL", MODEL_DEFAULT).strip() or MODEL_DEFAULT


def _permitir_fallback_small() -> bool:
    return str(os.getenv("CARTAO_PONTO_HTR_FALLBACK_SMALL", "1")).strip().lower() in {
        "1", "true", "sim", "yes", "on"
    }


def _modelo_local_pronto(nome_modelo: str) -> bool:
    """Confirma se o snapshot local possui arquivos mínimos para inferência."""
    fonte = _resolver_fonte_modelo_htr(nome_modelo)
    if not os.path.isdir(fonte):
        return False
    tem_pesos = (Path(fonte) / "model.safetensors").is_file() or (Path(fonte) / "pytorch_model.bin").is_file()
    return all((Path(fonte) / arquivo).is_file() for arquivo in ("config.json", "preprocessor_config.json")) and tem_pesos


def _resolver_fonte_modelo_htr(nome_modelo: str) -> str:
    """Aponta para um snapshot local completo do modelo, quando existir."""
    candidato = Path(str(nome_modelo or ""))
    if candidato.is_dir():
        return str(candidato)

    cache_raiz = os.getenv("HF_HOME", "").strip()
    cache_hub = Path(cache_raiz) / "hub" if cache_raiz else Path.home() / ".cache" / "huggingface" / "hub"
    modelo_cache = cache_hub / ("models--" + str(nome_modelo).replace("/", "--")) / "snapshots"
    if not modelo_cache.is_dir():
        return str(nome_modelo)

    snapshots = []
    for snapshot in modelo_cache.iterdir():
        if not snapshot.is_dir():
            continue
        tem_pesos = (snapshot / "model.safetensors").is_file() or (snapshot / "pytorch_model.bin").is_file()
        if (snapshot / "config.json").is_file() and tem_pesos and (snapshot / "preprocessor_config.json").is_file():
            snapshots.append(snapshot)
    if not snapshots:
        return str(nome_modelo)
    return str(max(snapshots, key=lambda p: p.stat().st_mtime_ns))


def _normalizar(texto: str) -> str:
    txt = unicodedata.normalize("NFKD", str(texto or ""))
    txt = "".join(ch for ch in txt if not unicodedata.combining(ch))
    txt = re.sub(r"\s+", " ", txt).strip().upper()
    return txt


def _nome_limpo(nome: str) -> str:
    txt = unicodedata.normalize("NFKD", str(nome or ""))
    txt = "".join(ch for ch in txt if not unicodedata.combining(ch))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _nome_valido(nome: str) -> bool:
    nome = _nome_limpo(nome)
    if not nome:
        return False
    if re.search(r"\d", nome):
        return False
    partes = [p for p in nome.split() if p]
    if len(partes) < 2 or len(partes) > 6:
        return False
    up = _normalizar(nome)
    bloqueios = [
        "EMPREGADOR", "RAZAO", "SOCIAL", "ASSINATURA", "QUINZENA", "HORARIO",
        "JORNADA", "CNPJ", "CPF", "CTPS", "LTDA", "EIRELI", "EPP", "S/A",
        "FOLHA", "PONTO", "HORAS", "TOTAL", "EMPRESA", "LOCAL", "TRABALHO",
    ]
    if any(b in up for b in bloqueios):
        return False
    return True


def _score_similaridade(a: str, b: str) -> float:
    a_n = _normalizar(a)
    b_n = _normalizar(b)
    if not a_n or not b_n:
        return 0.0
    return max(fuzz.token_sort_ratio(a_n, b_n), fuzz.partial_ratio(a_n, b_n)) / 100.0


def _to_bgr(imagem: Any):
    arr = np.array(imagem)
    if arr.size == 0:
        return None
    if len(arr.shape) == 2:
        return cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    if arr.shape[2] == 4:
        return cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
    return arr


def htr_modelo_info() -> Dict[str, Any]:
    nome_modelo = _nome_modelo_configurado()
    fonte = _resolver_fonte_modelo_htr(nome_modelo)
    fonte_local = os.path.isdir(fonte)
    modelo_ativo = getattr(_HTR_MODEL, "_cartao_ponto_modelo", "") if _HTR_MODEL is not None else ""
    return {
        "modelo": nome_modelo,
        "modelo_ativo": modelo_ativo or (nome_modelo if _HTR_MODEL is not None else ""),
        "fonte": fonte,
        "modelo_local": fonte_local,
        "modelo_pronto": _modelo_local_pronto(nome_modelo),
        "carregado": _HTR_MODEL is not None and _HTR_PROCESSOR is not None,
        "disponivel": htr_disponivel(),
        "fallback_small_permitido": _permitir_fallback_small(),
        "device": _HTR_DEVICE or "",
    }


def htr_disponivel() -> bool:
    try:
        import torch  # noqa: F401
        from transformers import VisionEncoderDecoderModel, TrOCRProcessor  # noqa: F401
        return True
    except Exception:
        return False


def _preparar_imagem(imagem):
    img = _to_bgr(imagem)
    if img is None:
        return None
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    gray = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8)).apply(gray)
    h, w = gray.shape[:2]
    alvo = 1024
    if max(h, w) < alvo:
        escala = max(1.5, min(3.0, alvo / float(max(1, max(h, w)))))
        gray = cv2.resize(gray, None, fx=escala, fy=escala, interpolation=cv2.INTER_CUBIC)
    if float(np.mean(gray)) < 130.0:
        gray = cv2.bitwise_not(gray)
    return Image.fromarray(gray)


def carregar_modelo_htr(force_reload=False):
    global _HTR_MODEL, _HTR_PROCESSOR, _HTR_DEVICE
    if not force_reload and _HTR_MODEL is not None and _HTR_PROCESSOR is not None:
        return _HTR_MODEL, _HTR_PROCESSOR, _HTR_DEVICE
    if not htr_disponivel():
        return None, None, None

    import torch
    from transformers import TrOCRProcessor, VisionEncoderDecoderModel

    nome_modelo = _nome_modelo_configurado()
    _HTR_DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
    tentativas = [nome_modelo]
    if nome_modelo == MODEL_DEFAULT and _permitir_fallback_small():
        tentativas.append(MODEL_FALLBACK)

    ultimo_erro = None
    for nome_tentativa in tentativas:
        fonte_modelo = _resolver_fonte_modelo_htr(nome_tentativa)
        local_files_only = os.path.isdir(fonte_modelo) or str(os.getenv("HTR_LOCAL_FILES_ONLY", "0")).strip().lower() in {"1", "true", "sim", "yes", "on"}
        try:
            _HTR_PROCESSOR = TrOCRProcessor.from_pretrained(fonte_modelo, local_files_only=local_files_only)
            _HTR_MODEL = VisionEncoderDecoderModel.from_pretrained(fonte_modelo, local_files_only=local_files_only)
            _HTR_MODEL._cartao_ponto_modelo = nome_tentativa
            break
        except Exception as exc:
            ultimo_erro = exc
            _HTR_PROCESSOR = None
            _HTR_MODEL = None
    if _HTR_MODEL is None or _HTR_PROCESSOR is None:
        raise RuntimeError(f"Nao foi possivel carregar o TrOCR configurado ({nome_modelo}) ou o fallback Small: {ultimo_erro}") from ultimo_erro
    _HTR_MODEL.to(_HTR_DEVICE)
    _HTR_MODEL.eval()
    return _HTR_MODEL, _HTR_PROCESSOR, _HTR_DEVICE


def localizar_recorte_nome_cartao_ponto(recortes: Dict[str, Any]):
    for chave in ("nome_htr", "faixa_nome_direita", "faixa_nome_esquerda", "faixa_nome", "cabecalho_direito", "cabecalho_esquerdo", "topo", "pagina_inteira_recortada"):
        img = (recortes or {}).get(chave)
        if img is not None and getattr(img, "size", 0) > 0:
            return img, chave
    return None, ""


def executar_htr_local_imagem(imagem) -> Dict[str, Any]:
    if not htr_disponivel():
        return {
            "texto": "",
            "confianca": 0.0,
            "metodo": "htr_local_indisponivel",
            "disponivel": False,
        }

    try:
        modelo, processor, device = carregar_modelo_htr()
        if modelo is None or processor is None:
            return {
                "texto": "",
                "confianca": 0.0,
                "metodo": "htr_local_indisponivel",
                "disponivel": False,
            }

        img = _preparar_imagem(imagem)
        if img is None:
            return {
                "texto": "",
                "confianca": 0.0,
                "metodo": "htr_local_imagem_invalida",
                "disponivel": True,
            }

        import torch

        pixel_values = processor(images=img, return_tensors="pt").pixel_values.to(device)
        with torch.no_grad():
            generated_ids = modelo.generate(
                pixel_values,
                max_new_tokens=int(os.getenv("CARTAO_PONTO_HTR_MAX_TOKENS", "32") or "32"),
            )
        texto = processor.batch_decode(generated_ids, skip_special_tokens=True)[0].strip()
        return {
            "texto": texto,
            "confianca": _qualidade_texto(texto),
            "metodo": "trocr_local",
            "modelo": htr_modelo_info()["modelo"],
            "disponivel": True,
        }
    except Exception as exc:
        return {
            "texto": "",
            "confianca": 0.0,
            "metodo": "htr_local_erro",
            "erro": str(exc),
            "disponivel": False,
        }


def _qualidade_texto(texto: str) -> float:
    txt = str(texto or "").strip()
    if not txt:
        return 0.0
    letras = sum(ch.isalpha() for ch in txt)
    palavras = len(re.findall(r"\b[\wÀ-ÿ]{2,}\b", txt))
    ratio = letras / max(1, len(txt))
    return round(min(0.95, 0.30 + (ratio * 0.55) + min(0.10, palavras * 0.01)), 4)


def extrair_nome_htr_cartao_ponto(imagem_ou_recortes, nomes_esperados=None) -> Dict[str, Any]:
    nomes_esperados = [n for n in (nomes_esperados or []) if str(n or "").strip()]
    recorte_chave = ""
    if isinstance(imagem_ou_recortes, dict):
        imagem, recorte_chave = localizar_recorte_nome_cartao_ponto(imagem_ou_recortes)
    else:
        imagem = imagem_ou_recortes
    if imagem is None:
        return {
            "nome": "",
            "nome_encontrado": False,
            "confianca": 0.0,
            "origem": "htr_sem_imagem",
            "metodo": "htr_local",
            "recorte": recorte_chave,
            "diagnostico": {"disponivel": htr_disponivel(), "modelo": htr_modelo_info()["modelo"]},
        }

    resultado = executar_htr_local_imagem(imagem)
    texto = _nome_limpo(resultado.get("texto") or "")
    if nomes_esperados and texto:
        melhor_ref = ""
        melhor_sim = 0.0
        for ref in nomes_esperados:
            sim = _score_similaridade(texto, ref)
            if sim > melhor_sim:
                melhor_sim = sim
                melhor_ref = ref
        if melhor_ref and melhor_sim >= 0.55:
            texto = _nome_limpo(melhor_ref)
            resultado["confianca"] = round(max(float(resultado.get("confianca") or 0.0), melhor_sim), 4)

    if not _nome_valido(texto):
        return {
            "nome": "",
            "nome_encontrado": False,
            "confianca": float(resultado.get("confianca") or 0.0),
            "origem": "htr_ruidoso",
            "metodo": resultado.get("metodo", "htr_local"),
            "recorte": recorte_chave,
            "diagnostico": {"resultado_htr": resultado, "disponivel": htr_disponivel(), "modelo": htr_modelo_info()["modelo"]},
        }

    return {
        "nome": texto.title(),
        "nome_encontrado": True,
        "confianca": float(resultado.get("confianca") or 0.0),
        "origem": "htr_local",
        "metodo": resultado.get("metodo", "htr_local"),
        "recorte": recorte_chave,
        "diagnostico": {"resultado_htr": resultado, "disponivel": htr_disponivel(), "modelo": htr_modelo_info()["modelo"]},
    }


def construir_nome_consenso_cartao_ponto(
    nome_base="",
    nome_tesseract="",
    nome_paddle="",
    nome_htr="",
    nomes_esperados=None,
):
    nomes_esperados = [n for n in (nomes_esperados or []) if str(n or "").strip()]
    fontes = [
        ("base_ocr", nome_base, 0.30),
        ("tesseract", nome_tesseract, 0.20),
        ("paddleocr", nome_paddle, 0.25),
        ("htr_local", nome_htr, 0.45),
    ]
    evidencias: List[Dict[str, Any]] = []
    candidatos = []

    for origem, texto, peso in fontes:
        nome = _nome_limpo(texto)
        if not _nome_valido(nome):
            continue
        if origem == "htr_local" and not texto:
            continue
        confianca = 0.0
        if origem == "htr_local":
            confianca = 0.85 if nome else 0.0
        elif origem == "paddleocr":
            confianca = 0.72
        elif origem == "tesseract":
            confianca = 0.65
        else:
            confianca = 0.60
        evidencias.append({
            "origem": origem,
            "nome": nome,
            "peso": peso,
            "confianca": round(confianca, 4),
        })
        candidatos.append({
            "origem": origem,
            "nome": nome,
            "confianca": confianca,
            "peso": peso,
        })

    if not candidatos:
        return {
            "nome": "",
            "nome_encontrado": False,
            "confianca": 0.0,
            "origem": "nao_encontrado",
            "evidencias": evidencias,
            "diagnostico_htr": {"disponivel": htr_disponivel(), "modelo": htr_modelo_info()["modelo"]},
        }

    grupos = []
    for cand in candidatos:
        encaixado = False
        for grupo in grupos:
            if _score_similaridade(cand["nome"], grupo["representante"]) >= 0.82:
                grupo["itens"].append(cand)
                if cand["origem"] == "htr_local" or cand["confianca"] > grupo["representante_conf"]:
                    grupo["representante"] = cand["nome"]
                    grupo["representante_conf"] = cand["confianca"]
                    grupo["representante_origem"] = cand["origem"]
                encaixado = True
                break
        if not encaixado:
            grupos.append({
                "representante": cand["nome"],
                "representante_conf": cand["confianca"],
                "representante_origem": cand["origem"],
                "itens": [cand],
            })

    melhor = None
    for grupo in grupos:
        score = 0.0
        fontes = set()
        tem_htr = False
        for item in grupo["itens"]:
            fontes.add(item["origem"])
            if item["origem"] == "htr_local":
                tem_htr = True
            score += float(item["peso"]) * float(item["confianca"])
        score += 0.05 * max(0, len(grupo["itens"]) - 1)
        if tem_htr:
            score += 0.10

        representante = grupo["representante"]
        if nomes_esperados:
            melhor_ref = ""
            melhor_sim = 0.0
            for ref in nomes_esperados:
                sim = _score_similaridade(representante, ref)
                if sim > melhor_sim:
                    melhor_sim = sim
                    melhor_ref = ref
            if melhor_sim >= 0.82:
                representante = melhor_ref
                score += 0.15
            elif melhor_sim >= 0.72:
                score += 0.08

        score = min(0.99, score)
        item = {
            "nome": _nome_limpo(representante).title(),
            "nome_encontrado": True,
            "confianca": round(score, 4),
            "origem": "consenso_htr_local" if tem_htr else "consenso_ocr_local",
            "evidencias": evidencias,
            "itens": grupo["itens"],
            "diagnostico_htr": {"disponivel": htr_disponivel(), "modelo": htr_modelo_info()["modelo"]},
        }
        if (melhor is None) or (item["confianca"] > melhor["confianca"]):
            melhor = item

    return melhor or {
        "nome": "",
        "nome_encontrado": False,
        "confianca": 0.0,
        "origem": "nao_encontrado",
        "evidencias": evidencias,
        "diagnostico_htr": {"disponivel": htr_disponivel(), "modelo": htr_modelo_info()["modelo"]},
    }
