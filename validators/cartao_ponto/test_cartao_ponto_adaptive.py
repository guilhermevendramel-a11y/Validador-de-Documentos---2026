import unittest

import cv2
import numpy as np

from services.cartao_ponto_adaptive import analisar_marcacoes_adaptativas, detectar_blocos_documento


def _tabela_sintetica(colunas_horario=4):
    imagem = np.full((720, 1100), 255, dtype=np.uint8)
    x0, y0 = 120, 100
    largura_coluna = 110
    altura_linha = 70
    total_colunas = colunas_horario + 1  # dia/data + horários
    total_linhas = 8  # cabeçalho + sete dias
    x1 = x0 + largura_coluna * total_colunas
    y1 = y0 + altura_linha * total_linhas
    for indice in range(total_colunas + 1):
        x = x0 + indice * largura_coluna
        cv2.line(imagem, (x, y0), (x, y1), 0, 2)
    for indice in range(total_linhas + 1):
        y = y0 + indice * altura_linha
        cv2.line(imagem, (x0, y), (x1, y), 0, 2)
    # Preenche horários repetidos em dias diferentes, sem depender de texto.
    for dia in range(1, total_linhas):
        for coluna in range(colunas_horario):
            if dia % 3 != 0 or coluna < 2:
                xa = x0 + (coluna + 1) * largura_coluna + 18
                ya = y0 + dia * altura_linha + 20
                cv2.putText(imagem, "08:00", (xa, ya), cv2.FONT_HERSHEY_SIMPLEX, 0.55, 0, 2)
    return imagem


class TestCartaoPontoAdaptive(unittest.TestCase):
    def test_detecta_cartao_com_area_util(self):
        blocos = detectar_blocos_documento(_tabela_sintetica())
        self.assertTrue(blocos)

    def test_conta_quatro_colunas_de_horario(self):
        resultado = analisar_marcacoes_adaptativas(_tabela_sintetica(4))
        self.assertTrue(resultado["disponivel"])
        self.assertEqual(resultado["tabelas"][0]["quantidade_colunas_horario"], 4)
        self.assertGreater(resultado["qtd_marcacoes_individuais"], 0)

    def test_conta_seis_colunas_sem_limitar_a_quatro(self):
        resultado = analisar_marcacoes_adaptativas(_tabela_sintetica(6))
        self.assertTrue(resultado["disponivel"])
        self.assertEqual(resultado["tabelas"][0]["quantidade_colunas_horario"], 6)
        self.assertGreater(resultado["qtd_marcacoes_individuais"], 0)


if __name__ == "__main__":
    unittest.main()
