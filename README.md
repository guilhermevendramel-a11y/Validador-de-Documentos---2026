# Validador Gestao Documental - Next.js

Este projeto agora usa Next.js como servidor web local. A logica pesada de OCR e validacao continua em Python e e chamada pelas rotas do Next.js.

## Rodar localmente

1. Instale as dependencias Python:

```powershell
pip install -r requirements.txt
```

2. Instale as dependencias do Next.js:

```powershell
npm install
```

3. Inicie o servidor:

```powershell
npm run dev
```

Abra `http://localhost:8000`.

## Observacoes

- As rotas antigas foram mantidas: `/validar_fgts`, `/validar_inss`, `/validar_holerite`, etc.
- Se o comando Python da maquina nao for `python`, defina `PYTHON_BIN` antes de subir o Next:

```powershell
$env:PYTHON_BIN="py"
npm run dev
```

- O arquivo `app.py` antigo foi preservado como referencia, mas o servidor principal passa a ser o Next.js.
- Neste ambiente, Node.js e Git foram configurados em `tools/` e adicionados ao PATH do usuario.

## Conferencia de colaboradores do FGTS Digital

Na integração do portal MSE, a rota `POST /validar_fgts` pode receber o cadastro da aba de colaboradores junto com os PDFs:

- `competencia` ou `competencia_portal`: competência do cadastro no portal, no formato `MM/AAAA`;
- `colaboradores_cadastrados`: lista JSON de nomes, por exemplo `[{"nome":"João da Silva"}, {"nome":"Maria Souza"}]`;
- `relatorio_fgts` ou `fgts_digital`: PDF do FGTS Digital;
- `guia_fgts`: guia e comprovante, quando aplicável.

O retorno inclui `conferencia_colaboradores`, com `encontrados`, `nao_encontrados`, `nao_cadastrados`, `competencia_ok`, `ok` e `devolutiva`. A comparação considera somente o nome, ignorando maiúsculas, acentos, pontuação e espaços extras. Divergência de competência ou de colaboradores também é incluída nos erros da validação.
# Validador-de-Documentos---2026
