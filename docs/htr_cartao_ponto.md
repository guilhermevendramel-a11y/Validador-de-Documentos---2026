# HTR Cartao Ponto

Esta base agora usa uma camada local de HTR para nomes manuscritos no fluxo do cartao ponto.

O fluxo principal permanece independente de um formulario fixo: a pagina e as
regioes detectadas sao lidas primeiro, e a analise adaptativa de tabelas aceita
quantidade variavel de blocos e colunas. O TrOCR recebe somente recortes que
precisam de leitura manuscrita.

## Fluxo

1. Corrige rotacao/perspectiva do recorte util.
2. Localiza a faixa de nome.
3. Executa HTR local no recorte manuscrito.
4. Compara com Tesseract e PaddleOCR.
5. Consolida um nome final com consenso e diagnostico.

## Setup do modelo

```powershell
python -m pip install -r requirements.txt
python scripts/setup_htr_model.py
```

## Modelo padrao

- `microsoft/trocr-base-handwritten`

O modelo `microsoft/trocr-small-handwritten` permanece como fallback opcional
para computadores com pouca memoria ou quando o Base nao puder ser carregado.

## Variavel util

- `CARTAO_PONTO_HTR_MODEL`
- `CARTAO_PONTO_HTR_FALLBACK_SMALL=1`
- `HTR_LOCAL_FILES_ONLY=1` para impedir downloads durante a execucao.

## Saida

O processamento passa a carregar diagnostico HTR no retorno do cartao ponto, incluindo modelo, disponibilidade, device e evidencias do nome.

O fallback `PaddleOCR-VL` existe somente quando `CARTAO_PONTO_PADDLE_VL_ATIVO=1`;
ele nao e carregado por padrao em CPU/Windows.
