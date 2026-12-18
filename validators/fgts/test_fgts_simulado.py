import unittest
from unittest.mock import patch

from validators.fgts.rules import validar_fgts
from validators.fgts.secoes import detectar_secoes, validar_secoes
from validators.fgts.validator import FGTSValidator, conferir_colaboradores_fgts


class TestFGTSSimulado(unittest.TestCase):
    def test_validar_secoes_reconhece_tomadores_de_servico(self):
        texto = """
        RELAÇÃO DE TRABALHADORES
        RELAÇÃO DE CATEGORIAS
        RELAÇÃO DE ESTABELECIMENTOS
        RELAÇÃO DE TIPOS DE VALOR
        RELAÇÃO DE TOMADORES DE SERVIÇO
        """

        secoes = validar_secoes(texto)

        self.assertTrue(secoes["Relação de Trabalhadores"])
        self.assertTrue(secoes["Relação de Categorias"])
        self.assertTrue(secoes["Relação de Estabelecimentos"])
        self.assertTrue(secoes["Relação de Tipos de Valor"])
        self.assertTrue(secoes["Relação de Tomadores de Serviço"])

    def test_detectar_secoes_mapeia_paginas_sem_confundir_cabecalhos(self):
        paginas = [
            {"pagina": 1, "texto": "Relação de Trabalhadores\nEstabelecimento: 1"},
            {"pagina": 2, "texto": "Relação de Categorias\nEstabelecimento: 1\nEstabelecimento: 2"},
            {"pagina": 3, "texto": "Total FGTS\nDescrição das categorias"},
            {"pagina": 4, "texto": "Relação de Tipos de Valor\nEstabelecimento: 1\nEstabelecimento: 2"},
            {"pagina": 5, "texto": "Relação de Tomadores de Serviço\nTomador: 90.000.00000/00"},
        ]

        secoes = detectar_secoes("", paginas=paginas)

        self.assertEqual(secoes["Relação de Trabalhadores"]["paginas"], [1])
        self.assertEqual(secoes["Relação de Categorias"]["paginas"], [2, 3])
        self.assertEqual(secoes["Relação de Estabelecimentos"]["paginas"], [])
        self.assertEqual(secoes["Relação de Tipos de Valor"]["paginas"], [4])
        self.assertEqual(secoes["Relação de Tomadores de Serviço"]["paginas"], [5])

    def test_detectar_secoes_considera_continuacao_de_categorias(self):
        paginas = [
            {"pagina": 1, "texto": "Relação de Categorias\nCategoria Qtd. Trabalhadores"},
            {"pagina": 2, "texto": "Total FGTS\nDescrição das categorias:\n101 - Empregado"},
        ]

        secoes = detectar_secoes("", paginas=paginas)

        self.assertEqual(secoes["Relação de Categorias"]["paginas"], [1, 2])

    def test_detectar_secoes_exige_titulo_proprio_para_estabelecimentos(self):
        paginas = [
            {
                "pagina": 1,
                "texto": (
                    "Relação de Categorias\n"
                    "Estabelecimento: 78.023.116/0001-33\n"
                    "Total do Estabelecimento"
                ),
            },
            {
                "pagina": 2,
                "texto": "Relação de Estabelecimentos\nCNPJ\nRazão Social",
            },
        ]

        secoes = detectar_secoes("", paginas=paginas)

        self.assertEqual(secoes["Relação de Estabelecimentos"]["paginas"], [2])

    def test_validar_fgts_trata_tomadores_como_excecao(self):
        relatorio = {
            "empresa": "EMPRESA TESTE LTDA",
            "competencia": "04/2026",
            "valor_total": 100.0,
            "documentos_detectados": {
                "relacao_trabalhadores": True,
                "relacao_categorias": True,
                "relacao_estabelecimentos": True,
                "relacao_tipo_valor": True,
                "relacao_tomadores": False,
            },
            "tomadores": [],
        }
        guia = {
            "empresa": "EMPRESA TESTE LTDA",
            "competencia": "04/2026",
            "valor_total": 100.0,
            "data_pagamento": "05/04/2026",
        }

        resultado = validar_fgts(relatorio, guia, {}, "04/2026")

        self.assertEqual(resultado["status"], "Parcial")
        self.assertTrue(any("Tomadores de Serviço" in aviso for aviso in resultado["avisos"]))
        self.assertFalse(any("Tomador" in erro for erro in resultado["erros"]))

    def test_conferencia_colaboradores_por_nome_e_competencia(self):
        resultado = conferir_colaboradores_fgts(
            [{"nome": "João da Silva"}, {"nome": "Maria Souza"}],
            ["JOAO DA SILVA", "Pedro Santos"],
            competencia_fgts="08/2026",
            competencia_portal="08/2026",
        )

        self.assertTrue(resultado["ativo"])
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["encontrados"], ["JOAO DA SILVA"])
        self.assertEqual(resultado["nao_encontrados"], ["Pedro Santos"])
        self.assertEqual(resultado["nao_cadastrados"], ["Maria Souza"])
        self.assertTrue(resultado["competencia_ok"])

    def test_conferencia_colaboradores_reprova_competencia_divergente(self):
        resultado = conferir_colaboradores_fgts(
            ["João da Silva"],
            ["JOAO DA SILVA"],
            competencia_fgts="08/2026",
            competencia_portal="09/2026",
        )

        self.assertFalse(resultado["ok"])
        self.assertFalse(resultado["competencia_ok"])
        self.assertIn("competência divergente", resultado["devolutiva"])

    @patch("validators.fgts.validator.extrair_colaboradores_fgts_digital", return_value=[{"nome": "JOAO"}])
    @patch(
        "validators.fgts.validator.validar_secoes",
        return_value={
            "Relação de Trabalhadores": True,
            "Relação de Categorias": True,
            "Relação de Estabelecimentos": True,
            "Relação de Tipos de Valor": True,
            "Relação de Tomadores de Serviço": False,
        },
    )
    @patch(
        "validators.fgts.validator.extrair_resumo_guia_comprovante",
        return_value={
            "empresa": "EMPRESA TESTE LTDA",
            "competencia": "04/2026",
            "valor_guia": 100.0,
            "valor_comprovante": 100.0,
            "data_pagamento": "05/04/2026",
        },
    )
    @patch(
        "validators.fgts.validator.extrair_resumo_fgts_digital",
        return_value={
            "empresa": "EMPRESA TESTE LTDA",
            "competencia": "04/2026",
            "valor_total": 100.0,
            "tomadores": [],
        },
    )
    @patch("validators.fgts.validator.extrair_texto_fgts", return_value="texto fgts")
    def test_fgts_validator_nao_reprova_quando_tomadores_nao_aparecem(
        self,
        _mock_texto,
        _mock_resumo_rel,
        _mock_resumo_guia,
        _mock_validar_secoes,
        _mock_colaboradores,
    ):
        resultado = FGTSValidator().analisar("relatorio.pdf", "guia.pdf", "04/2026")

        self.assertEqual(resultado["status"], "Parcial")
        self.assertTrue(any("Tomadores de Serviço" in aviso for aviso in resultado["avisos"]))
        self.assertFalse(any("Tomador" in erro for erro in resultado["erros"]))


if __name__ == "__main__":
    unittest.main()
