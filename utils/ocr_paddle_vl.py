"""Fallback opcional do PaddleOCR-VL para documentos muito difíceis.

Não é carregado por padrão. A integração é isolada para que o cartão ponto
continue funcionando em CPU somente com Tesseract/PP-OCRv5/TrOCR.
"""

import os
from typing import Any, Dict

import numpy as np

_READER = None


def paddle_vl_habilitado() -> bool:
    return str(os.getenv("CARTAO_PONTO_PADDLE_VL_ATIVO", "0")).strip().lower() in {
        "1", "true", "sim", "yes", "on"
    }


def executar_paddle_vl_imagem(imagem: Any, lang: str = "pt") -> Dict[str, Any]:
    global _READER
    if not paddle_vl_habilitado() or imagem is None or getattr(imagem, "size", 0) == 0:
        return {"texto": "", "linhas": [], "metodo": "paddleocr_vl_indisponivel", "qualidade": 0.0}
    try:
        from paddleocr import PaddleOCRVL

        if _READER is None:
            _READER = PaddleOCRVL()
        arr = np.asarray(imagem)
        resultado = _READER.predict(arr)
        textos = []
        linhas = []
        for item in resultado or []:
            if not isinstance(item, dict):
                continue
            for chave in ("rec_texts", "texts", "text"):
                valores = item.get(chave)
                if isinstance(valores, str):
                    valores = [valores]
                if isinstance(valores, (list, tuple)):
                    for valor in valores:
                        if str(valor).strip():
                            textos.append(str(valor).strip())
                    break
        texto = "\n".join(textos).strip()
        return {
            "texto": texto,
            "linhas": linhas,
            "metodo": "paddleocr_vl",
            "modelo": "PaddleOCR-VL",
            "qualidade": min(1.0, len(texto) / 500.0) if texto else 0.0,
        }
    except Exception as exc:
        return {"texto": "", "linhas": [], "metodo": "paddleocr_vl_falha", "qualidade": 0.0, "erro": str(exc)}
