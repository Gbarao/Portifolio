# Saídas SPED Fiscal

Relatório de **saídas** a partir do SPED Fiscal (EFD ICMS/IPI), para uma ou várias empresas: uma grade com valor
contábil, BC ICMS, ICMS, alíquota média, ICMS-ST, FCP, IPI, PIS e COFINS por Empresa/Filial → CFOP → Destinatário →
Item → Nota Fiscal. Execução 100% local (DuckDB embarcado + Parquet); nenhum dado sai da máquina.

Programa separado da "Consolidação Fiscal SPED" (entradas SPED Fiscal × EFD-Contribuições). Não lê EFD-Contribuições
(os arquivos são ignorados na importação) e não tem Bloco M, cruzamento, auditoria, busca por fornecedor nem as telas
de conteúdo bruto dos arquivos.

## Instalação e execução

Requisito: Python 3.11 ou superior (testado com 3.13).

| Sistema | Instalar (uma vez) | Abrir |
|---|---|---|
| Windows | `instalar.bat` | atalho **Saidas SPED Fiscal** na Área de Trabalho ou `iniciar.bat`; `iniciar_demonstracao.bat` / `abrir_no_navegador.bat` |
| macOS/Linux | `./instalar.sh` | `./iniciar.sh` |

```bash
python -m app.main                 # abre a aplicação (janela nativa se pywebview estiver instalado)
python -m app.main --browser       # abre no navegador local (http://127.0.0.1:8785)
python -m app.main --demo          # gera arquivos SPED de exemplo, importa e abre a interface
python -m app.main --importar D:\SPED\2024   # importação em lote pela linha de comando (sem interface)
python -m app.main --reconsolidar  # remonta a base de saídas a partir do cache Parquet (sem os TXT)
```

| Variável | Uso |
|---|---|
| `SPED_DATA_DIR` | move o cofre de dados (padrão: `./data`) |
| `SPED_PARSER_WORKERS` | número de processos de leitura (padrão: núcleos − 1) |
| `SPED_DUCKDB_MEMORY` | teto de RAM do DuckDB (padrão `60%`) |
| `SPED_UI_PORT` | porta local da interface (padrão 8785; a Consolidação usa 8765) |
| `SPED_UI_MAX_ROWS` | linhas enviadas à grade (padrão 5.000; a linha TOTAL considera todas) |

## Arquitetura

| Camada | Implementação |
|---|---|
| Detecção | `parser/detector.py`: tipo pelo registro 0000, finalidade (original/retificadora), CNPJ, competência e SHA-256 |
| Parsing | `parser/sped_fiscal.py`: leitura em streaming, em processos paralelos (`spawn`). Guarda só documentos com `IND_OPER=1` (C100, C500, D100, D500, D700) e seus filhos (C170, C190, C191, C590, D190, D590, D730), além de 0150/0200/0205. As linhas de entrada nem são divididas em campos. Para no 9999 |
| Normalização | `parser/normalizer.py`: buffers colunares → PyArrow (`DECIMAL(18,6)` e datas) → Parquet ZSTD por arquivo |
| Montagem | `database/build.py`: monta as saídas **de cada arquivo uma única vez, na importação**, a partir dos Parquet daquele arquivo (regras locais ao arquivo) e grava a conferência nota a nota contra o C190 |
| Banco | `database/engine.py`: DuckDB em arquivo único (`data/sped_master.duckdb`), carga transacional por arquivo, deduplicação por hash, retificadoras e remoção por `file_id` |
| Agregadas | `database/aggregates.py`: `agg_filial`, `agg_fornecedor`, `agg_produto`, `agg_item`, atualizadas só nas competências afetadas; o roteador escolhe a menor tabela capaz de responder |
| Análise | `database/analytics.py` (relatório dinâmico, árvore, mês a mês, notas) e `database/filter_builder.py` (regras JSON → SQL parametrizado com whitelist) |
| API local | `api/server.py`: FastAPI em 127.0.0.1 |
| Interface | React + TypeScript + Tailwind (`frontend/`), compilada em `app/web` |
| Exportação | `exporter/excel_writer.py`: XLSX em streaming, CSV padrão BR e Parquet |

## Regras das saídas

1. Documentos com `IND_OPER = 1` (C100, C500, D100, D500, D700); `COD_SIT` 02, 03, 04 e 05 ficam fora.
2. Com C170: uma linha por item, valores do C170; base = VL_ITEM − VL_DESC + ICMS-ST + IPI. A diferença para o VL_OPR do
   analítico de mesmo CST + CFOP + alíquota é rateada pelo VL_ITEM (centavos no maior item): o total fecha com o C190.
3. Sem C170: uma linha por registro analítico (C190, C590, D190, D590, D730), com os valores dele; sem item/NCM.
4. FCP: C191 do C190 (`VL_FCP_OP`, `VL_FCP_ST`, `VL_FCP_RET`), rateado como o valor; colunas `vl_fcp`, `vl_fcp_st`,
   `vl_fcp_ret`. C101/D101 (EC 87/2015): `vl_fcp_uf_dest`, `vl_icms_uf_dest`, `vl_icms_uf_rem`, rateados entre as
   linhas da nota pelo valor contábil (centavos na maior linha).
   `PARSER_VERSION` (sped_fiscal.py) marca cada arquivo (`versao_leitura`); arquivos de versão anterior são relidos
   ao reimportar (o hash igual não bloqueia) ou por `POST /api/hub/reread` (caminho original).
5. PIS/COFINS: do C170 quando há item; sem item, VL_PIS/VL_COFINS do documento rateados entre os analíticos pelo valor.
6. Destinatário = participante do documento (0150 do próprio arquivo); sem participante = `SEM PARTICIPANTE (CONSUMIDOR FINAL)`.
7. Item unificado: de-para global pelo 0205 e pelo `COD_ANT_ITEM` do 0200 (vigente na competência mais recente),
   aplicado só às filiais afetadas por cada importação.
8. Conferência (`fato_saidas_conf`): por nota, soma das linhas × analíticos do próprio arquivo (valor, BC ICMS, ICMS,
   ICMS-ST, IPI), tolerância de R$ 0,01.

Nomes internos de colunas foram mantidos da Consolidação (`cnpj_cpf_fornecedor`, `uf_fornecedor`...), mas aqui
representam o **destinatário**; a interface mostra "Destinatário".

## Por que é rápido

- Nenhuma linha bruta é guardada (a Consolidação guarda todas as linhas dos TXT para as telas de conteúdo bruto e,
  na versão 2.4.x, monta as saídas a partir delas, de uma vez, para todos os arquivos).
- Cada arquivo é montado na importação, em uma transação; importar um arquivo novo não refaz os anteriores.
- Abrir o programa não executa montagem nenhuma (exceto se a versão da base mudar: `FATO_VERSION`).

- Parser descarta documentos de entrada pelo campo IND_OPER antes de dividir a linha; leitura com buffer de 1 MB.
- Montagem por arquivo: CNPJ/CPF, nome e UF do destinatário calculados uma vez por participante (não por linha);
  sem ORDER BY na gravação; contagem e conferência lidas da tabela temporária do arquivo (não varrem a base).
- Agregados atualizados por competência, cada uma em sua transação (memória limitada mesmo com muitos estados).
- Limite de memória do DuckDB pela RAM real (`sysconf` ou `GlobalMemoryStatusEx` no Windows).

Medição v1.1.0 (4 núcleos, base sintética de `tests/perf_gen.py`: 12 arquivos, 346 MB, 2,4 milhões de linhas,
720 mil linhas de saída): importação 27 s / pico 0,9 GB; com `memory_limit` 120 MB: 35 s / 280 MB;
reconstrução completa 25,5 s (v1.0.0: 29,7 s), resultado idêntico (EXCEPT ALL = 0 em fato e conferência).

```bash
python -m tests.perf_gen DESTINO 20000 4 3   # 20 mil notas de saída (+20 mil de entrada) × 4 filiais × 3 meses
```

## Testes

```bash
python -m pytest -q
```
