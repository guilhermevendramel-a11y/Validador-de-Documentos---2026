"""Baixa e cacheia o modelo HTR usado pelo cartao ponto."""

import argparse
import os


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--model",
        default=os.getenv("CARTAO_PONTO_HTR_MODEL", os.getenv("HTR_MODEL", "microsoft/trocr-base-handwritten")),
    )
    args = parser.parse_args()

    try:
        from transformers import TrOCRProcessor, VisionEncoderDecoderModel
    except Exception as exc:
        raise SystemExit(
            "Transformers nao instalado. Rode: python -m pip install transformers huggingface_hub safetensors accelerate sentencepiece\n"
            f"Detalhe: {exc}"
        )

    print(f"[HTR] Baixando/carregando: {args.model}")
    TrOCRProcessor.from_pretrained(args.model)
    VisionEncoderDecoderModel.from_pretrained(args.model)
    print("[HTR] Modelo salvo no cache com sucesso.")
    print("[HTR] Para forcar modo offline depois: $env:HTR_LOCAL_FILES_ONLY='1' (PowerShell)")


if __name__ == "__main__":
    main()
