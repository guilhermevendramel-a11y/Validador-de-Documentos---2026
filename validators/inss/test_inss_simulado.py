import unittest
from unittest.mock import patch

from validators.inss.dctfweb import validar_dctfweb
from validators.inss.guia_comprovante import validar_guias_comprovantes
from validators.inss.secoes import detectar_secoes_dctfweb
from validators.inss.validator import INSSValidator


class TestINSSSimulado(unittest.TestCase):
    def test_validar_dctfweb_mantem_relatorio_creditos_como_falso_quando_ausente(self):
        texto = """
        RECIBO DE ENTREGA DA DCTFWEB
        DECLARACAO COMPLETA
        RELATORIO DE DEBITOS
        """

        dados = validar_dctfweb(texto, "04/2026")

        self.assertFalse(dados["relatorio_creditos"])

    def test_validar_dctfweb_prioriza_valor_total_do_debito(self):
        texto = """
        DCTFWEB
        PERIODO DE APURACAO 05/2026
        SALDO A PAGAR 3.105,73
        TOTAL R$ 56.554,26 R$ 56.554,26
        RECIBO DE ENTREGA
        DECLARACAO COMPLETA
        RELATORIO DE DEBITOS
        """

        dados = validar_dctfweb(texto, "05/2026")

        self.assertEqual(dados["valor"], "56.554,26")
        self.assertEqual(dados["valor_float"], 56554.26)

    def test_detectar_secoes_dctfweb_mapeia_paginas_e_tolera_ocr_de_acentos(self):
        paginas = [
            {"pagina": 1, "texto": "RECIBO DE ENTREGA DA DCTFWEB"},
            {"pagina": 2, "texto": "RELAT�RIO DA DECLARA��O COMPLETA\nDADOS INICIAIS"},
            {"pagina": 3, "texto": "RELAT�RIO DE D�BITOS\nD�BITO APURADO"},
        ]

        secoes = detectar_secoes_dctfweb("", paginas=paginas)

        self.assertEqual(secoes["Recibo de Entrega"]["paginas"], [1])
        self.assertEqual(secoes["Declaração Completa"]["paginas"], [2])
        self.assertEqual(secoes["Relatório de Débitos"]["paginas"], [3])
        self.assertFalse(secoes["Relatório de Créditos"]["encontrado"])

    def test_validar_dctfweb_considera_creditos_opcionais(self):
        texto = """
        RECIBO DE ENTREGA DA DCTFWEB
        RELATORIO DA DECLARACAO COMPLETA - DCTFWEB
        RELATORIO DE DEBITOS
        PERIODO DE APURACAO 04/2026
        TOTAL R$ 100,00
        """

        dados = validar_dctfweb(texto, "04/2026")

        self.assertTrue(dados["recibo_entrega"])
        self.assertTrue(dados["declaracao_completa"])
        self.assertTrue(dados["relatorio_debitos"])
        self.assertFalse(dados["relatorio_creditos"])
        self.assertEqual(dados["paginas_secoes"]["Relatório de Débitos"], [1])

    def test_consolida_varias_guias_e_comprovantes_sem_somar_paginas_de_continuacao(self):
        paginas = [
            {
                "pagina": 1,
                "texto": """
                Documento de Arrecadacao de Receitas Federais
                CNPJ 78.023.116/0001-33
                MSE ENGENHARIA LTDA
                Numero do Documento 07.16.26258.5823782-7
                PA:08/2026
                Valor Total do Documento
                26.135,79
                """,
            },
            {
                "pagina": 2,
                "texto": """
                Documento de Arrecadacao de Receitas Federais
                Totais 26.135,79
                """,
            },
            {
                "pagina": 3,
                "texto": """
                Comprovante de pagamento - DARF
                Numero do documento: 07.16.26258.5823782-7
                valor total: R$ 26.135,79
                data do pagamento: 18/09/2026
                """,
            },
            {
                "pagina": 4,
                "texto": """
                Documento de Arrecadacao de Receitas Federais
                CNPJ 78.023.116/0001-33
                MSE ENGENHARIA LTDA
                Numero do Documento 07.16.26258.5820607-7
                PA:08/2026
                Valor Total do Documento
                335.283,43
                """,
            },
            {
                "pagina": 5,
                "texto": """
                Comprovante de pagamento - DARF
                Numero do documento: 07.16.26258.5820607-7
                valor total: R$ 335.283,43
                data do pagamento: 18/09/2026
                """,
            },
        ]

        dados = validar_guias_comprovantes(paginas, "08/2026")

        self.assertEqual(dados["consolidacao"]["qtd_guias"], 2)
        self.assertEqual(dados["consolidacao"]["qtd_comprovantes"], 2)
        self.assertEqual(dados["valor_guia"], 361419.22)
        self.assertEqual(dados["valor_comprovante"], 361419.22)
        self.assertEqual(dados["consolidacao"]["guias_sem_comprovante"], [])

    @patch("validators.inss.validator.extrair_texto_inss")
    @patch("validators.inss.validator.validar_dctfweb")
    @patch("validators.inss.validator.validar_guia_comprovante")
    def test_inss_validator_aceita_dctf_sem_relatorio_creditos(
        self,
        mock_validar_guia_comprovante,
        mock_validar_dctfweb,
        mock_extrair_texto_inss,
    ):
        mock_extrair_texto_inss.side_effect = [
            "GUIA INSS\nEMPRESA TESTE LTDA\nVALOR: R$ 100,00",
            "DCTFWEB\nEMPRESA TESTE LTDA\nRECIBO DE ENTREGA\nDECLARACAO COMPLETA\nRELATORIO DE DEBITOS",
        ]
        mock_validar_guia_comprovante.return_value = {
            "empresa": "EMPRESA TESTE LTDA",
            "empresa_nome": "EMPRESA TESTE LTDA",
            "cnpj": "00.000.000/0001-00",
            "competencia": "04/2026",
            "valor_guia": 100.0,
            "valor_comprovante": 100.0,
            "data_pagamento": "05/04/2026",
            "pagamento_identificado": True,
            "valor": 100.0,
            "erro": False,
        }
        mock_validar_dctfweb.return_value = {
            "empresa": "EMPRESA TESTE LTDA",
            "empresa_nome": "EMPRESA TESTE LTDA",
            "cnpj": "00.000.000/0001-00",
            "competencia": "04/2026",
            "valor": "100,00",
            "valor_float": 100.0,
            "recibo_entrega": True,
            "relatorio_debitos": True,
            "relatorio_creditos": False,
            "declaracao_completa": True,
            "resumo_debitos": True,
            "declaracao": True,
        }

        resultado = INSSValidator().analisar("guia.pdf", "dctf.pdf", "04/2026")

        self.assertEqual(resultado["status"], "Aprovado")
        self.assertEqual(resultado["relatorio_creditos_ok"], "NA")
        self.assertTrue(resultado["estrutura_dctf_ok"])
        self.assertFalse(any("Creditos" in erro or "Cr" in erro for erro in resultado["erros"]))
        self.assertTrue(
            any(
                str(item.get("item", "")).lower().startswith("relat")
                and item.get("ok") == "NA"
                for item in resultado["validacoes"]
            )
        )

    def test_inss_validator_aprova_empresa_quando_nome_e_identificado_nos_dois_documentos(self):
        texto_guia = """
        GUIA INSS
        RAZAO SOCIAL: FNEC CONSULTORIA E SERVICOS TECNICOS LTDA
        CNPJ: 22.958.374/0001-57
        PERIODO DE APURACAO 05/2026
        VALOR TOTAL DO DOCUMENTO
        56.554,26
        COMPROVANTE DE PAGAMENTO
        VALOR PAGO: 56.554,26
        PAGO EM 20/06/2026
        """
        texto_dctf = """
        DCTFWEB
        NOME DO CONTRIBUINTE FNEC CONSULTORIA E SERVICOS TECNICOS LTDA
        CNPJ 22.958.374/0001-57
        PERIODO DE APURACAO 05/2026
        TOTAL R$ 56.554,26
        RECIBO DE ENTREGA
        DECLARACAO COMPLETA
        RELATORIO DE DEBITOS
        """

        with patch("validators.inss.validator.extrair_texto_inss", side_effect=[texto_guia, texto_dctf]):
            resultado = INSSValidator().analisar("guia.pdf", "dctf.pdf", "05/2026")

        self.assertEqual(resultado["empresa"], "FNEC CONSULTORIA E SERVICOS TECNICOS LTDA")
        self.assertTrue(resultado["empresa_ok"])
        self.assertEqual(
            next(item for item in resultado["validacoes"] if item["item"] == "Empresa")["ok"],
            True,
        )
        self.assertEqual(resultado["status"], "Aprovado")


if __name__ == "__main__":
    unittest.main()
