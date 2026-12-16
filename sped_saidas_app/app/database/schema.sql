-- =====================================================================================
-- Estruturas permanentes (controle, filtros, snapshots, sessão, referências e base de saídas)
-- Os registros do SPED Fiscal ficam em Parquet (data/parquet_store); o banco guarda a base já montada.
-- =====================================================================================

CREATE SEQUENCE IF NOT EXISTS seq_arquivo START 1;
CREATE SEQUENCE IF NOT EXISTS seq_filtro START 1;
CREATE SEQUENCE IF NOT EXISTS seq_snapshot START 1;
CREATE SEQUENCE IF NOT EXISTS seq_log START 1;

CREATE TABLE IF NOT EXISTS sys_arquivos_importados (
    id_arquivo        BIGINT PRIMARY KEY,
    hash_sha256       VARCHAR NOT NULL,
    tipo_sped         VARCHAR NOT NULL,          -- ICMS_IPI
    cnpj              VARCHAR,                   -- CNPJ do 0000 (estabelecimento)
    nome              VARCHAR,
    uf                VARCHAR,
    competencia       VARCHAR NOT NULL,          -- AAAA-MM
    dt_ini            DATE,
    dt_fin            DATE,
    finalidade        VARCHAR,                   -- ORIGINAL | RETIFICADORA
    cod_ver           VARCHAR,
    caminho_origem    VARCHAR,
    tamanho_bytes     BIGINT,
    linhas            BIGINT,
    documentos        BIGINT,
    data_importacao   TIMESTAMP DEFAULT current_timestamp,
    ativo             BOOLEAN DEFAULT TRUE,
    substituido_por   BIGINT,
    data_substituicao TIMESTAMP
);
-- versão da leitura do TXT (sped_fiscal.PARSER_VERSION); bases antigas ficam com 1 e são relidas ao reimportar
ALTER TABLE sys_arquivos_importados ADD COLUMN IF NOT EXISTS versao_leitura INTEGER DEFAULT 1;

CREATE TABLE IF NOT EXISTS sys_log_importacao (
    id        BIGINT PRIMARY KEY DEFAULT nextval('seq_log'),
    data      TIMESTAMP DEFAULT current_timestamp,
    arquivo   VARCHAR,
    acao      VARCHAR,     -- IMPORTADO | DUPLICADO | SUBSTITUIDO | IGNORADO | ERRO | REMOVIDO
    mensagem  VARCHAR
);

CREATE TABLE IF NOT EXISTS sys_filtros_salvos (
    id             BIGINT PRIMARY KEY DEFAULT nextval('seq_filtro'),
    nome           VARCHAR NOT NULL,
    categoria      VARCHAR,
    definicao_json VARCHAR NOT NULL,
    criado_em      TIMESTAMP DEFAULT current_timestamp,
    atualizado_em  TIMESTAMP DEFAULT current_timestamp
);

CREATE TABLE IF NOT EXISTS sys_snapshots_analises (
    id             BIGINT PRIMARY KEY DEFAULT nextval('seq_snapshot'),
    nome           VARCHAR NOT NULL,
    anotacoes      VARCHAR,
    criado_em      TIMESTAMP DEFAULT current_timestamp,
    contexto_json  VARCHAR,      -- filtros globais, regras, hierarquia, métricas
    arquivo        VARCHAR,      -- parquet imutável em data/snapshots
    linhas         BIGINT,
    hash_sha256    VARCHAR       -- integridade do parquet congelado
);

CREATE TABLE IF NOT EXISTS sys_meta (chave VARCHAR PRIMARY KEY, valor VARCHAR);

CREATE TABLE IF NOT EXISTS sys_sessao (
    chave VARCHAR PRIMARY KEY,
    valor VARCHAR,
    atualizado_em TIMESTAMP DEFAULT current_timestamp
);

-- Tabela IBGE: 2 primeiros dígitos do código do município -> UF
CREATE TABLE IF NOT EXISTS ref_uf_ibge (cod VARCHAR PRIMARY KEY, uf VARCHAR);

-- Item sintético por modelo de documento
CREATE TABLE IF NOT EXISTS ref_item_sintetico (cod_mod VARCHAR PRIMARY KEY, cod_item VARCHAR);

-- De-para de códigos de item informado por arquivo (0205 e COD_ANT_ITEM do 0200) e o vigente (o mais recente)
CREATE TABLE IF NOT EXISTS sf_depara (file_id BIGINT, cnpj_filial VARCHAR, competencia VARCHAR, cod_ant VARCHAR, cod_atual VARCHAR);
CREATE TABLE IF NOT EXISTS dim_item_depara (cnpj_filial VARCHAR, cod_ant VARCHAR, cod_atual VARCHAR, competencia VARCHAR);

-- =====================================================================================
-- Base de saídas do SPED Fiscal (uma linha por item do C170 ou por registro analítico quando a nota não tem item)
-- Montada arquivo a arquivo na importação (app/database/build.py).
-- =====================================================================================
CREATE TABLE IF NOT EXISTS fato_saidas (
    competencia               VARCHAR,
    cnpj_filial               VARCHAR,
    nome_filial               VARCHAR,
    uf_filial                 VARCHAR,
    raiz_cnpj_filial          VARCHAR,
    origem                    VARCHAR,       -- SF_C170 | SF_C190_SINTETICO | SF_C590_SINTETICO | SF_D190_SINTETICO | ...
    reg_doc                   VARCHAR,
    file_id                   BIGINT,
    doc_id                    BIGINT,
    cod_part                  VARCHAR,
    cnpj_cpf_fornecedor       VARCHAR,       -- destinatário (cliente) — nome da coluna mantido por compatibilidade
    raiz_cnpj_fornecedor      VARCHAR,
    razao_social_fornecedor   VARCHAR,
    uf_fornecedor             VARCHAR,       -- UF do destinatário (município do 0150; EX = exterior)
    cod_mod                   VARCHAR,
    cod_sit                   VARCHAR,
    ind_emit                  VARCHAR,
    serie                     VARCHAR,
    num_doc                   VARCHAR,
    chave                     VARCHAR,
    dt_doc                    DATE,
    dt_e_s                    DATE,
    num_item                  BIGINT,
    cod_item                  VARCHAR,
    cod_item_unificado        VARCHAR,
    chave_item_global         VARCHAR,
    descr_item                VARCHAR,
    descr_compl               VARCHAR,
    tipo_item                 VARCHAR,
    cod_ncm                   VARCHAR,
    ex_tipi                   VARCHAR,       -- código EX da TIPI (0200, campo EX_IPI)
    cest                      VARCHAR,
    cod_barra                 VARCHAR,
    unid                      VARCHAR,
    cfop                      VARCHAR,
    cod_nat                   VARCHAR,
    cst_icms                  VARCHAR,
    aliq_icms                 DECIMAL(18,6),
    cst_ipi                   VARCHAR,
    aliq_ipi                  DECIMAL(18,6),
    cst_pis                   VARCHAR,
    aliq_pis                  DECIMAL(18,6),
    cst_cofins                VARCHAR,
    aliq_cofins               DECIMAL(18,6),
    cod_cta                   VARCHAR,
    qtd                       DECIMAL(18,5),
    vl_item                   DECIMAL(18,2),
    vl_desc                   DECIMAL(18,2),
    vl_rateio_c190            DECIMAL(18,2), -- diferença rateada para fechar com VL_OPR do C190
    vl_contabil               DECIMAL(18,2),
    vl_bc_icms                DECIMAL(18,2),
    vl_icms                   DECIMAL(18,2),
    vl_bc_icms_st             DECIMAL(18,2),
    vl_icms_st                DECIMAL(18,2),
    vl_fcp                    DECIMAL(18,2), -- C191 VL_FCP_OP (rateado como o valor)
    vl_fcp_st                 DECIMAL(18,2), -- C191 VL_FCP_ST
    vl_fcp_ret                DECIMAL(18,2), -- C191 VL_FCP_RET
    vl_fcp_uf_dest            DECIMAL(18,2), -- C101/D101 (rateado pelo valor contábil da nota)
    vl_icms_uf_dest           DECIMAL(18,2), -- C101/D101
    vl_icms_uf_rem            DECIMAL(18,2), -- C101/D101
    vl_bc_ipi                 DECIMAL(18,2),
    vl_ipi                    DECIMAL(18,2),
    vl_bc_pis                 DECIMAL(18,2),
    vl_pis                    DECIMAL(18,2),
    vl_bc_cofins              DECIMAL(18,2),
    vl_cofins                 DECIMAL(18,2),
    -- imposto das linhas que têm a base correspondente (> 0): numerador da alíquota média ponderada
    vl_icms_cbc               DECIMAL(18,2),
    vl_icms_st_cbc            DECIMAL(18,2),
    vl_ipi_cbc                DECIMAL(18,2),
    vl_pis_cbc                DECIMAL(18,2),
    vl_cofins_cbc             DECIMAL(18,2),
    flag_item_sintetico       BOOLEAN,
    flag_sem_c190             BOOLEAN,
    doc_key                   BIGINT         -- identificador inteiro do documento (contagem distinta rápida)
);

-- Conferência nota a nota: soma das linhas da base x registros analíticos do próprio arquivo
CREATE TABLE IF NOT EXISTS fato_saidas_conf (
    competencia VARCHAR, cnpj_filial VARCHAR, reg_doc VARCHAR, cod_mod VARCHAR, num_doc VARCHAR, serie VARCHAR,
    dt_doc DATE, chave VARCHAR, cfops VARCHAR, itens BIGINT, sped_valor DOUBLE, rel_valor DOUBLE,
    sped_bc_icms DOUBLE, rel_bc_icms DOUBLE, sped_icms DOUBLE, rel_icms DOUBLE, sped_icms_st DOUBLE, rel_icms_st DOUBLE,
    sped_ipi DOUBLE, rel_ipi DOUBLE, sem_analitico BOOLEAN, file_id BIGINT, doc_id BIGINT
);
