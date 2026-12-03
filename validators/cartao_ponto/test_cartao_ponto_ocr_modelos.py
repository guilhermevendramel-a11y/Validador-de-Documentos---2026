import os
import sys
import types
import unittest
from unittest.mock import patch

import numpy as np

import utils.ocr_paddle as ocr_paddle
from utils.ocr_paddle import _configuracao_modelo_paddle


class TestCartaoPontoOCRModelos(unittest.TestCase):
    def setUp(self):
        self.original = os.environ.get("CARTAO_PONTO_PADDLE_MODELO")
        self.original_ativo = os.environ.get("CARTAO_PONTO_PADDLE_ATIVO")
        os.environ.pop("CARTAO_PONTO_PADDLE_MODELO", None)
        os.environ["CARTAO_PONTO_PADDLE_ATIVO"] = "1"

    def tearDown(self):
        if self.original is None:
            os.environ.pop("CARTAO_PONTO_PADDLE_MODELO", None)
        else:
            os.environ["CARTAO_PONTO_PADDLE_MODELO"] = self.original
        if self.original_ativo is None:
            os.environ.pop("CARTAO_PONTO_PADDLE_ATIVO", None)
        else:
            os.environ["CARTAO_PONTO_PADDLE_ATIVO"] = self.original_ativo

    def test_padrao_e_ppocrv5_server(self):
        self.assertEqual(
            _configuracao_modelo_paddle(),
            {
                "perfil": "server",
                "det": "PP-OCRv5_server_det",
                "rec": "PP-OCRv5_server_rec",
            },
        )

    def test_mobile_e_opcao_para_computador_com_pouca_memoria(self):
        os.environ["CARTAO_PONTO_PADDLE_MODELO"] = "mobile"
        self.assertEqual(_configuracao_modelo_paddle()["det"], "PP-OCRv5_mobile_det")
        self.assertEqual(_configuracao_modelo_paddle()["rec"], "PP-OCRv5_mobile_rec")

    def test_valor_desconhecido_volta_para_server(self):
        os.environ["CARTAO_PONTO_PADDLE_MODELO"] = "modelo-inexistente"
        self.assertEqual(_configuracao_modelo_paddle()["perfil"], "server")

    def test_paddle_precisa_ser_habilitado_explicitamente(self):
        os.environ["CARTAO_PONTO_PADDLE_ATIVO"] = "0"
        self.assertFalse(ocr_paddle.paddle_ocr_habilitado())

    def test_chamada_paddle_recebe_modelos_ppocrv5(self):
        chamadas = []

        class FakePaddleOCR:
            def __init__(self, **kwargs):
                chamadas.append(kwargs)

            def predict(self, imagem):
                return [{
                    "rec_texts": ["JOAO SILVA"],
                    "rec_scores": [0.95],
                    "rec_boxes": [[[0, 0], [20, 0], [20, 10], [0, 10]]],
                }]

        modulo_fake = types.SimpleNamespace(PaddleOCR=FakePaddleOCR)
        ocr_paddle._PADDLE_READERS.clear()
        with patch.dict(sys.modules, {"paddleocr": modulo_fake}):
            resultado = ocr_paddle.executar_paddleocr_imagem(np.zeros((20, 40, 3), dtype=np.uint8), lang="pt")

        self.assertEqual(resultado["metodo"], "paddleocr")
        self.assertEqual(resultado["modelo"], "PP-OCRv5_server_rec")
        self.assertEqual(resultado["modelo_deteccao"], "PP-OCRv5_server_det")
        self.assertEqual(chamadas[0]["text_detection_model_name"], "PP-OCRv5_server_det")
        self.assertEqual(chamadas[0]["text_recognition_model_name"], "PP-OCRv5_server_rec")


if __name__ == "__main__":
    unittest.main()
