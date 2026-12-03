def validar_cartao_ponto(colaboradores):
    print("\n[PONTO-RULES] =================")

    erros = []
    avisos = []

    if not colaboradores:
        erros.append("Nenhum colaborador encontrado no documento.")

    total = len(colaboradores)
    sem_assinatura = []
    assinatura_inconclusiva = []
    assinatura_fora_zona = []
    assinatura_digital_sem_foto = []
    competencia_divergente = []
    sem_marcacao = []
    marcacao_revisar = []
    com_indicio_rasura = []
    sem_data = []

    for c in colaboradores:
        nome = c.get("nome", "Desconhecido")

        if not c.get("assinatura"):
            sem_assinatura.append(nome)
        elif c.get("assinatura_tipo") == "inconclusiva":
            assinatura_inconclusiva.append(nome)

        confianca = float(c.get("assinatura_confianca") or 0)
        if c.get("assinatura") and c.get("assinatura_origem") == "yolo" and confianca < 0.25:
            avisos.append(
                f"Colaborador {nome} possui assinatura detectada com baixa confianca YOLO: {round(confianca, 2)}."
            )

        if c.get("assinatura") and c.get("assinatura_tipo") == "manual/rubrica":
            zona = c.get("assinatura_zona")
            if zona and zona not in {"rodape", "meio"}:
                assinatura_fora_zona.append(nome)

        tipo_assinatura = str(c.get("assinatura_tipo") or "").lower()
        e_digital = bool(c.get("assinatura_digital")) or "digital" in tipo_assinatura
        if e_digital and not bool(c.get("foto_facial")):
            assinatura_digital_sem_foto.append(nome)

        if c.get("competencia_ok") is False:
            competencia_divergente.append(f"{nome} ({c.get('competencia') or '-'})")

        if not c.get("marcacoes"):
            sem_marcacao.append(nome)
        elif c.get("marcacoes_leitura_revisar") or c.get("marcacoes_status") == "REVISAR":
            marcacao_revisar.append(nome)
        if c.get("indicio_rasura_horario_britanico"):
            com_indicio_rasura.append(nome)

        if not c.get("datado"):
            sem_data.append(nome)

    if sem_assinatura:
        for nome in sem_assinatura:
            erros.append(f"Colaborador {nome} sem assinatura/rubrica identificada.")

    if assinatura_inconclusiva:
        for nome in assinatura_inconclusiva:
            avisos.append(f"Colaborador {nome} com assinatura inconclusiva.")

    if assinatura_fora_zona:
        for nome in assinatura_fora_zona:
            avisos.append(f"Colaborador {nome} possui assinatura detectada fora da zona esperada.")

    if assinatura_digital_sem_foto:
        for nome in assinatura_digital_sem_foto:
            erros.append(f"Colaborador {nome} possui assinatura digital sem foto facial identificada.")

    if competencia_divergente:
        erros.append("Competencia divergente para: " + ", ".join(competencia_divergente))

    if sem_marcacao:
        # Dias sem batida podem representar falta, admissao/desligamento ou
        # contrato parcial. A ausencia de registros nao e, sozinha, erro de
        # leitura nem motivo para reprovar o cartao.
        avisos.append(
            "Nenhuma marcação identificada para: "
            + ", ".join(sem_marcacao)
            + ". Conferir faltas, admissão/desligamento ou período trabalhado."
        )
    if marcacao_revisar:
        avisos.append(
            "Marcações identificadas, mas é necessário revisar a interpretação dos horários: "
            + ", ".join(marcacao_revisar)
        )
    if com_indicio_rasura:
        erros.append("Indicio de rasura por horario rigido (britanico): " + ", ".join(com_indicio_rasura))

    if sem_data:
        avisos.append("Colaborador(es) sem data: " + ", ".join(sem_data))

    if erros:
        status = "Reprovado"
    elif avisos:
        status = "Parcial"
    else:
        status = "Aprovado"

    print(f"[PONTO-RULES] STATUS={status}")
    return {
        "status": status,
        "erros": erros,
        "avisos": avisos,
        "resumo": {
            "total_colaboradores": total,
            "sem_assinatura": len(sem_assinatura),
            "assinatura_inconclusiva": len(assinatura_inconclusiva),
            "assinatura_fora_zona": len(assinatura_fora_zona),
            "assinatura_digital_sem_foto": len(assinatura_digital_sem_foto),
            "competencia_divergente": len(competencia_divergente),
            "sem_marcacao": len(sem_marcacao),
            "marcacao_revisar": len(marcacao_revisar),
            "com_indicio_rasura": len(com_indicio_rasura),
            "sem_data": len(sem_data),
        },
    }
