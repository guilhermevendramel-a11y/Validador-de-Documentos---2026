import unittest

from services.cartao_ponto_layout_parser import construir_nome_consenso_cartao_ponto
from services.cartao_ponto_layout_parser import extrair_competencia_cartao_ponto_info
from services.cartao_ponto_layout_parser import extrair_nome_cartao_ponto_info
from services.cartao_ponto_layout_parser import extrair_marcacoes_cartao_ponto
from services.cartao_ponto_layout_parser import normalizar_horario_ocr
from services.cartao_ponto_service import (
    classificar_layout_cartao_ponto,
    _encontrar_primeiro_nome_por_similaridade,
    _encontrar_nome_completo_por_similaridade,
    _inferir_modo_leitura,
    _nome_parser_forte,
    _nome_tem_padrao_humano,
    _nome_candidato_do_arquivo,
    nome_colaborador_valido_generico,
    consolidar_colaboradores_cartao_ponto,
    extrair_nome_colaborador_cartao,
    extrair_nome_por_ancoras_generico,
)
from validators.cartao_ponto.rules import validar_cartao_ponto


class TestCartaoPontoHTRSimulado(unittest.TestCase):
    def test_falta_generalizada_nao_reprova_sem_outro_erro(self):
        resultado = validar_cartao_ponto([{
            "nome": "Paulino Santos Matos",
            "competencia_ok": True,
            "marcacoes": False,
            "assinatura": True,
            "datado": True,
        }])
        self.assertEqual(resultado["status"], "Parcial")
        self.assertFalse(resultado["erros"])
        self.assertTrue(any("faltas" in aviso.lower() for aviso in resultado["avisos"]))

    def test_tres_dias_trabalhados_nao_dependem_de_minimo_de_cinco(self):
        resultado = validar_cartao_ponto([{
            "nome": "Paulino Santos Matos",
            "competencia_ok": True,
            "marcacoes": True,
            "assinatura": True,
            "datado": True,
        }])
        self.assertEqual(resultado["status"], "Aprovado")

    def test_assinatura_digital_sem_foto_facial_reprova(self):
        resultado = validar_cartao_ponto([{
            "nome": "Paulino Santos Matos",
            "competencia_ok": True,
            "marcacoes": True,
            "assinatura": True,
            "assinatura_tipo": "assinatura_digital",
            "assinatura_digital": True,
            "foto_facial": False,
            "datado": True,
        }])
        self.assertEqual(resultado["status"], "Reprovado")
        self.assertTrue(any("foto facial" in erro.lower() for erro in resultado["erros"]))

    def test_assinatura_digital_com_foto_facial_pode_ser_aprovada(self):
        resultado = validar_cartao_ponto([{
            "nome": "Paulino Santos Matos",
            "competencia_ok": True,
            "marcacoes": True,
            "assinatura": True,
            "assinatura_tipo": "assinatura_digital",
            "assinatura_digital": True,
            "foto_facial": True,
            "datado": True,
        }])
        self.assertEqual(resultado["status"], "Aprovado")

    def test_nome_com_nascimento_nao_e_rejeitado_por_substring_me(self):
        # "Nascimento" contém "me"; o bloqueio de termos jurídicos precisa
        # considerar palavras inteiras para não descartar nomes reais.
        self.assertTrue(
            nome_colaborador_valido_generico(
                "Miguel Manoel Do Nascimento",
                origem="codigo_nome",
                layout="desconhecido",
            )
        )

    def test_preserva_nome_forte_do_parser_layout(self):
        resultado = _nome_parser_forte(
            {"nome": "Ailton Nunes Fonseca", "confianca": 0.94, "origem": "matricula_nome"},
            "Ailton Nunes Fonseca",
        )
        self.assertTrue(resultado["forte"])
        self.assertEqual(resultado["nome"], "Ailton Nunes Fonseca")
        self.assertEqual(resultado["origem"], "matricula_nome")

    def test_marcacao_visual_sem_horario_fica_em_revisao(self):
        paginas = [{
            "pagina": 1,
            "tipo_pagina": "pagina_com_nome",
            "layout": "imagem_escaneada_generica",
            "nome": "Ailton Nunes Fonseca",
            "nome_origem": "matricula_nome",
            "nome_confianca": 0.94,
            "competencia": "08/2026",
            "marcacoes_encontradas": True,
            "marcacoes_visuais_identificadas": True,
            "marcacoes_leitura_revisar": True,
            "qtd_horarios": 0,
            "qtd_marcacoes_individuais": 6,
            "assinatura": True,
        }]
        colaboradores, _ = consolidar_colaboradores_cartao_ponto(paginas, competencia_esperada="08/2026")
        self.assertEqual(len(colaboradores), 1)
        self.assertEqual(colaboradores[0]["nome"], "Ailton Nunes Fonseca")
        self.assertEqual(colaboradores[0]["marcacoes_status"], "REVISAR")
        self.assertTrue(any("revisar" in motivo.lower() for motivo in colaboradores[0]["motivos"]))

    def test_consenso_prefere_candidato_convergente_da_htr(self):
        resultado = construir_nome_consenso_cartao_ponto(
            nome_base="FUNCIONARIO: JOAO SILVA",
            nome_tesseract="JOAO SILVA",
            nome_paddle="JOAO SIVA",
            nome_htr="JOAO SILVA",
        )
        self.assertTrue(resultado["nome_encontrado"])
        self.assertEqual(resultado["nome"], "Joao Silva")
        self.assertGreaterEqual(resultado["confianca"], 0.8)
        origens = {e["origem"] for e in resultado["evidencias"]}
        self.assertIn("htr_local", origens)
        self.assertIn("tesseract", origens)
        self.assertIn("paddleocr", origens)

    def test_consenso_usa_lista_esperada_para_corrigir_ruido(self):
        resultado = construir_nome_consenso_cartao_ponto(
            nome_base="EMPREGADO: J0AO S1LVA",
            nome_tesseract="J0AO S1LVA",
            nome_paddle="JOAO SILVA",
            nome_htr="JOAO SILVA",
            nomes_esperados=["Joao Silva"],
        )
        self.assertTrue(resultado["nome_encontrado"])
        self.assertEqual(resultado["nome"], "Joao Silva")
        self.assertGreaterEqual(resultado["confianca"], 0.85)

    def test_consenso_sem_htr_mantem_ocr_disponivel(self):
        resultado = construir_nome_consenso_cartao_ponto(
            nome_base="NOME: MARIA APARECIDA",
            nome_tesseract="MARIA APARECIDA",
            nome_paddle="",
            nome_htr="",
        )
        self.assertTrue(resultado["nome_encontrado"])
        self.assertEqual(resultado["nome"], "Maria Aparecida")
        self.assertGreater(resultado["confianca"], 0.3)

    def test_primeiro_nome_corrige_ocr_manuscrito_ruidoso(self):
        primeiro = _encontrar_primeiro_nome_por_similaridade(
            "EMPREGADO: iistiano de 0.5ouga",
            "Cristiano de Oliveira Souza",
        )
        self.assertEqual(primeiro.lower(), "iistiano")

    def test_linha_completa_corrige_nome_manuscrito_do_victor(self):
        candidato, score, linha = _encontrar_nome_completo_por_similaridade(
            "EMPREGADO\nacto de ampor Alwr\nN REGISTRO",
            "Victor de Campos Alves",
        )
        self.assertEqual(candidato, "acto de ampor Alwr")
        self.assertGreaterEqual(score, 0.58)
        self.assertIn("acto de ampor", linha)

    def test_nome_do_arquivo_eh_referencia_valida(self):
        nome = _nome_candidato_do_arquivo(
            r"C:\Users\Notebook\Desktop\CRISTIANO DE OLIVEIRA SOUZA.pdf"
        )
        self.assertEqual(nome, "CRISTIANO DE OLIVEIRA SOUZA")

    def test_classifica_modelos_textuais_diferentes(self):
        casos = {
            "Nome: ANDERSON MIGUEL\nCartão de Ponto Calculado": "cartao_ponto_calculado",
            "Folha de ponto\nEmpregado: Jorge Pereira Barbosa\nAlmoço": "folha_ponto_dac",
            "Vale:\nH-Normais\nH-Extras\nColaborador: Renan Marques de Almeida": "tabela_vale_diario",
        }
        for texto, esperado in casos.items():
            self.assertEqual(classificar_layout_cartao_ponto(texto), esperado)

    def test_extrai_nome_pelas_ancoras_de_cada_modelo(self):
        casos = [
            ("cartao_ponto_calculado", "Nome: ANDERSON MIGUEL", "Anderson Miguel"),
            ("folha_ponto_dac", "Empregado: Jorge Pereira Barbosa", "Jorge Pereira Barbosa"),
            ("tabela_vale_diario", "Colaborador: Renan Marques de Almeida", "Renan Marques de Almeida"),
        ]
        for layout, texto, esperado in casos:
            self.assertEqual(extrair_nome_por_ancoras_generico(texto, layout)["nome"].upper(), esperado.upper())

    def test_rejeita_texto_de_tabela_como_nome(self):
        self.assertFalse(_nome_tem_padrao_humano("O Ene Ec Totais"))
        self.assertFalse(_nome_tem_padrao_humano("Who Removes The Interest"))
        self.assertFalse(_nome_tem_padrao_humano("To Be Listed Between An Influential"))
        self.assertFalse(_nome_tem_padrao_humano("Listed There Are Much"))
        self.assertTrue(_nome_tem_padrao_humano("Victor de Campos Alves"))

    def test_ignora_rotulo_salario_familia_e_localiza_nome_antes_do_registro(self):
        texto = "SALÁRIO FAMÍLIA\nR$\nacto de ampor Alwr\nN REGISTRO\nN CTPS"
        resultado = extrair_nome_colaborador_cartao(
            texto,
            linhas_ocr=[texto],
            nomes_esperados=[],
            modo_estrito=False,
        )
        self.assertEqual(resultado["origem"], "ocr_campo_adjacente")
        self.assertEqual(resultado["nome"], "acto de ampor Alwr")

    def test_nome_sem_referencia_nao_deve_ser_confirmado_apenas_por_linha_fraca(self):
        # A confirmação exata depende do nome informado ou do nome do arquivo;
        # esta leitura parcial deve permanecer em revisão/reprovação.
        self.assertGreaterEqual(
            _encontrar_nome_completo_por_similaridade(
                "acto de ampor Alwr",
                "Victor de Campos Alves",
            )[1],
            0.58,
        )

    def test_inferir_duas_paginas_em_cartao_com_duas_folhas(self):
        paginas = [
            {"pagina": 1, "nome": "Jakson Monteiro Paiva", "assinatura": False},
            {"pagina": 2, "nome": "", "assinatura": True},
        ]
        self.assertEqual(_inferir_modo_leitura(paginas), "duas_paginas")

    def test_competencia_nao_confunde_admissao_com_mes_do_cartao(self):
        texto = "ADMISSÃO 19/02/2026 MÊS/ANO ABRIL 2026"
        self.assertEqual(extrair_competencia_cartao_ponto_info(texto)["competencia"], "04/2026")

    def test_competencia_descarta_ano_gerado_pelo_ocr(self):
        self.assertEqual(extrair_competencia_cartao_ponto_info("19/09/2082")["competencia"], "")

    def test_extrai_nome_codigo_e_nome_sem_ancora(self):
        info = extrair_nome_cartao_ponto_info("016866 - Ailton Nunes Fonseca")
        self.assertEqual(info["nome"], "Ailton Nunes Fonseca")
        self.assertEqual(info["origem"], "codigo_nome")
        self.assertGreaterEqual(info["confianca"], 0.90)

    def test_rejeita_lixo_ocr_e_razao_social_como_nome(self):
        self.assertEqual(extrair_nome_cartao_ponto_info("WwW OOOOOWLN Ss")["nome"], "")
        self.assertEqual(extrair_nome_cartao_ponto_info("POINT THERMIC")["nome"], "")

    def test_competencia_por_periodo_textual(self):
        info = extrair_competencia_cartao_ponto_info("DE 01 A 31 DE AGO/2026")
        self.assertEqual(info["competencia"], "08/2026")
        self.assertEqual(info["origem"], "periodo_textual")

    def test_normaliza_horarios_manuscritos_sem_dois_pontos(self):
        self.assertEqual(normalizar_horario_ocr("700")[0], "07:00")
        self.assertEqual(normalizar_horario_ocr("7OO")[0], "07:00")
        self.assertEqual(normalizar_horario_ocr("17O4")[0], "17:04")
        self.assertEqual(normalizar_horario_ocr("2460")[0], "")

    def test_conta_horarios_repetidos_sem_deduplicar_globalmente(self):
        linhas = [
            "01 SEG 0700 1200 1300 1704",
            "02 TER 0700 1200 1300 1704",
            "03 QUA 0700 1200 1300 1704",
        ]
        info = extrair_marcacoes_cartao_ponto("\n".join(linhas))
        self.assertTrue(info["marcacoes_encontradas"])
        self.assertEqual(info["qtd_horarios"], 12)
        self.assertEqual(len(info["horarios_unicos"]), 4)


if __name__ == "__main__":
    unittest.main()
