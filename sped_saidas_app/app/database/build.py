"""Montagem da base de SAÍDAS — arquivo a arquivo, no momento da importação.

Toda regra é local ao arquivo (o documento, seus itens/analíticos e o 0150/0200 do próprio arquivo), então cada
SPED Fiscal é montado uma única vez, a partir dos Parquet tipados gerados pelo parser. Importar um arquivo novo
não refaz os anteriores; retificadora/remoção apagam só as linhas daquele arquivo.

Regras:
  * documentos com IND_OPER = 1 (C100, C500, D100, D500, D700), exceto COD_SIT 02/03/04/05;
  * com C170: uma linha por item; base = VL_ITEM − VL_DESC + ICMS-ST + IPI; a diferença para o VL_OPR do analítico de
    mesmo CST + CFOP + alíquota é rateada pelo VL_ITEM (centavos no maior item) — o total fecha com o C190;
  * sem C170 (regra geral da NF-e/NFC-e de emissão própria, que só tem C190): uma linha por registro analítico
    (C190, C590, D190, D590, D730), com os valores dele; sem item, NCM ou EX TIPI;
  * FCP: C191 do C190 (FCP próprio, ST e retido), rateado como o valor;
  * C101/D101 (EC 87/2015: FCP e ICMS da UF de destino, ICMS da UF de origem): por documento, rateado entre as linhas
    da nota pelo valor contábil (centavos na maior linha);
  * PIS/COFINS: do C170 quando há item; sem item, o VL_PIS/VL_COFINS do documento rateado entre as linhas
    analíticas pelo valor (sem base: não entram na alíquota média);
  * destinatário = participante do documento (0150 do próprio arquivo); NFC-e sem participante = "SEM PARTICIPANTE".
"""
from __future__ import annotations

from pathlib import Path

from app import config
from app.parser.normalizer import SCHEMAS

FATO = "fato_saidas"
CONF = "fato_saidas_conf"
SEM_PART = "SEM PARTICIPANTE"
_SQL_TYPES = {"s": "VARCHAR", "n": "DECIMAL(18,6)", "d": "DATE", "i": "BIGINT", "I": "BIGINT", "r": "VARCHAR"}
_TMP = ("s_doc", "s_item", "s_anal", "s_item_r", "s_lin", "s_lin2")


def _stage(cur, table: str, pq: Path) -> None:
    """Tabela temporária x_<tabela> com o Parquet do arquivo (ou vazia, se o arquivo não tem o registro)."""
    if pq.exists():
        cur.execute(f"CREATE OR REPLACE TEMP TABLE x_{table} AS SELECT * FROM read_parquet(?)", [str(pq)])
    else:
        ddl = ", ".join(f"{c} {_SQL_TYPES[t]}" for c, t in SCHEMAS[table])
        cur.execute(f"CREATE OR REPLACE TEMP TABLE x_{table} ({ddl})")


def build_file(cur, parquet_dir: Path, info: dict) -> int:
    """Monta as saídas de um arquivo (já dentro da transação do chamador). info: file_id, competencia, cnpj, nome, uf.
    Devolve o número de linhas gravadas."""
    fid = int(info["file_id"])
    for t in SCHEMAS:
        _stage(cur, t, parquet_dir / t / f"{fid}.parquet")
    sit = ", ".join(f"'{c}'" for c in config.COD_SIT_EXCLUIDOS)
    params = [info["competencia"], info["cnpj"]]
    cur.execute(f"""CREATE OR REPLACE TEMP TABLE s_doc AS
        SELECT d.file_id, d.doc_id, d.reg AS reg_doc, CAST($1 AS VARCHAR) AS competencia, CAST($2 AS VARCHAR) AS cnpj_filial,
               d.ind_emit, d.cod_part, d.cod_mod, d.cod_sit, d.ser, d.num_doc, d.chave, d.dt_doc, d.dt_e_s,
               d.vl_pis AS doc_pis, d.vl_cofins AS doc_cofins,
               k.fcp_dest AS doc_fcp_dest, k.icms_dest AS doc_icms_dest, k.icms_rem AS doc_icms_rem
        FROM x_sf_doc d
        LEFT JOIN (SELECT doc_id, sum(vl_fcp_uf_dest) AS fcp_dest, sum(vl_icms_uf_dest) AS icms_dest,
                          sum(vl_icms_uf_rem) AS icms_rem FROM x_sf_c101 GROUP BY doc_id) k ON k.doc_id = d.doc_id
        WHERE coalesce(d.cod_sit, '00') NOT IN ({sit})""", params)
    cur.execute("""CREATE OR REPLACE TEMP TABLE s_item AS
        SELECT i.* FROM x_sf_c170 i WHERE i.doc_id IN (SELECT doc_id FROM s_doc)""")
    cur.execute("""CREATE OR REPLACE TEMP TABLE s_anal AS
        WITH fcp AS (SELECT anal_id, sum(vl_fcp_op) AS fcp_op, sum(vl_fcp_st) AS fcp_st, sum(vl_fcp_ret) AS fcp_ret
                     FROM x_sf_c191 GROUP BY anal_id)
        SELECT a.file_id, a.doc_id, a.reg, coalesce(a.cst_icms, '') AS cst_k, coalesce(a.cfop, '') AS cfop_k,
               round(coalesce(a.aliq_icms, 0), 2) AS aliq_k, min(a.anal_id) AS anal_id, max(a.cst_icms) AS cst_icms,
               max(a.cfop) AS cfop, max(a.aliq_icms) AS aliq_icms, sum(coalesce(a.vl_opr, 0)) AS vl_opr,
               sum(a.vl_bc_icms) AS vl_bc_icms, sum(a.vl_icms) AS vl_icms, sum(a.vl_bc_icms_st) AS vl_bc_icms_st,
               sum(a.vl_icms_st) AS vl_icms_st, sum(a.vl_ipi) AS vl_ipi, sum(f.fcp_op) AS fcp_op, sum(f.fcp_st) AS fcp_st,
               sum(f.fcp_ret) AS fcp_ret
        FROM x_sf_anal a LEFT JOIN fcp f ON f.anal_id = a.anal_id
        WHERE a.doc_id IN (SELECT doc_id FROM s_doc)
        GROUP BY a.file_id, a.doc_id, a.reg, cst_k, cfop_k, aliq_k""")
    # rateio dos itens contra o analítico de mesmo CST + CFOP + alíquota
    cur.execute("""CREATE OR REPLACE TEMP TABLE s_item_r AS
        WITH b AS (
            SELECT i.*, coalesce(i.cst_icms, '') AS cst_k, coalesce(i.cfop, '') AS cfop_k,
                   round(coalesce(i.aliq_icms, 0), 2) AS aliq_k,
                   CAST(coalesce(i.vl_item, 0) - coalesce(i.vl_desc, 0) + coalesce(i.vl_icms_st, 0)
                        + coalesce(i.vl_ipi, 0) AS DECIMAL(18,2)) AS base,
                   abs(coalesce(i.vl_item, 0)) AS w
            FROM s_item i
        ), g AS (
            SELECT b.*, a.anal_id, a.vl_opr, a.fcp_op, a.fcp_st, a.fcp_ret,
                   sum(b.base) OVER k AS sum_base, sum(b.w) OVER k AS sum_w, count(*) OVER k AS n_k,
                   row_number() OVER (PARTITION BY b.doc_id, b.cst_k, b.cfop_k, b.aliq_k ORDER BY b.w DESC, b.num_item) AS rn
            FROM b LEFT JOIN s_anal a ON a.reg = 'C190' AND a.doc_id = b.doc_id
                 AND a.cst_k = b.cst_k AND a.cfop_k = b.cfop_k AND a.aliq_k = b.aliq_k
            WINDOW k AS (PARTITION BY b.doc_id, b.cst_k, b.cfop_k, b.aliq_k)
        ), s AS (
            SELECT g.*, CASE WHEN sum_w > 0 THEN w / sum_w ELSE 1.0 / n_k END AS share,
                   CAST(coalesce(vl_opr, 0) - sum_base AS DECIMAL(18,2)) AS diff
            FROM g
        ), r AS (
            SELECT s.*, CAST(round(diff * share, 2) AS DECIMAL(18,2)) AS a_diff,
                   CAST(round(coalesce(fcp_op, 0) * share, 2) AS DECIMAL(18,2)) AS a_fcp,
                   CAST(round(coalesce(fcp_st, 0) * share, 2) AS DECIMAL(18,2)) AS a_fcpst,
                   CAST(round(coalesce(fcp_ret, 0) * share, 2) AS DECIMAL(18,2)) AS a_fcpret
            FROM s
        )
        SELECT r.*,
               CASE WHEN anal_id IS NULL THEN 0 ELSE a_diff + CASE WHEN rn = 1 THEN diff - sum(a_diff) OVER k2 ELSE 0 END END
                   AS vl_rateio,
               CASE WHEN anal_id IS NULL OR fcp_op IS NULL THEN NULL
                    ELSE a_fcp + CASE WHEN rn = 1 THEN fcp_op - sum(a_fcp) OVER k2 ELSE 0 END END AS vl_fcp,
               CASE WHEN anal_id IS NULL OR fcp_st IS NULL THEN NULL
                    ELSE a_fcpst + CASE WHEN rn = 1 THEN fcp_st - sum(a_fcpst) OVER k2 ELSE 0 END END AS vl_fcp_st,
               CASE WHEN anal_id IS NULL OR fcp_ret IS NULL THEN NULL
                    ELSE a_fcpret + CASE WHEN rn = 1 THEN fcp_ret - sum(a_fcpret) OVER k2 ELSE 0 END END AS vl_fcp_ret
        FROM r WINDOW k2 AS (PARTITION BY doc_id, cst_k, cfop_k, aliq_k)""")
    # linhas: itens + analíticos sem item
    cur.execute(f"""CREATE OR REPLACE TEMP TABLE s_lin AS
        SELECT d.*, 'SF_C170' AS origem, r.num_item, r.cod_item, r.descr_compl, r.qtd, r.unid,
               CAST(coalesce(r.vl_item, 0) AS DECIMAL(18,2)) AS vl_item, CAST(coalesce(r.vl_desc, 0) AS DECIMAL(18,2)) AS vl_desc,
               r.vl_rateio AS vl_rateio_c190, CAST(r.base + r.vl_rateio AS DECIMAL(18,2)) AS vl_contabil, r.cst_icms, r.cfop,
               r.cod_nat, r.aliq_icms, r.vl_bc_icms, r.vl_icms, r.vl_bc_icms_st, r.vl_icms_st, r.vl_fcp, r.vl_fcp_st,
               r.vl_fcp_ret, r.cst_ipi, r.aliq_ipi, r.vl_bc_ipi, r.vl_ipi, r.cst_pis, r.aliq_pis, r.vl_bc_pis, r.vl_pis, r.cst_cofins,
               r.aliq_cofins, r.vl_bc_cofins, r.vl_cofins, r.cod_cta, FALSE AS flag_item_sintetico,
               r.anal_id IS NULL AS flag_sem_c190, r.num_item AS lid
        FROM s_item_r r JOIN s_doc d ON d.doc_id = r.doc_id
        UNION ALL BY NAME
        SELECT d.*, 'SF_' || a.reg || '_SINTETICO' AS origem, NULL::BIGINT AS num_item,
               CASE WHEN a.reg = 'C190' THEN '{config.ITEM_SINTETICO_C190}'
                    ELSE coalesce(m.cod_item, '_SERVICO_' || d.reg_doc || '_') END AS cod_item,
               NULL AS descr_compl, NULL AS qtd, NULL AS unid,
               CAST(a.vl_opr AS DECIMAL(18,2)) AS vl_item, 0 AS vl_desc, 0 AS vl_rateio_c190,
               CAST(a.vl_opr AS DECIMAL(18,2)) AS vl_contabil, a.cst_icms, a.cfop, NULL AS cod_nat, a.aliq_icms,
               a.vl_bc_icms, a.vl_icms, a.vl_bc_icms_st, a.vl_icms_st, a.fcp_op AS vl_fcp, a.fcp_st AS vl_fcp_st,
               a.fcp_ret AS vl_fcp_ret, NULL AS cst_ipi, NULL AS aliq_ipi, NULL AS vl_bc_ipi, a.vl_ipi, NULL AS cst_pis, NULL AS aliq_pis,
               NULL AS vl_bc_pis, NULL AS vl_pis, NULL AS cst_cofins, NULL AS aliq_cofins, NULL AS vl_bc_cofins,
               NULL AS vl_cofins, NULL AS cod_cta, TRUE AS flag_item_sintetico, FALSE AS flag_sem_c190,
               a.anal_id AS lid
        FROM s_anal a JOIN s_doc d ON d.doc_id = a.doc_id
        LEFT JOIN ref_item_sintetico m ON m.cod_mod = d.cod_mod
        WHERE a.reg <> 'C190' OR NOT EXISTS (SELECT 1 FROM s_item_r r WHERE r.doc_id = a.doc_id AND r.anal_id = a.anal_id)""")
    # PIS/COFINS do documento rateado entre as linhas sem item (documentos sem nenhum C170);
    # C101/D101 do documento rateado entre todas as linhas da nota (mesmo peso: valor contábil)
    cur.execute("""CREATE OR REPLACE TEMP TABLE s_lin2 AS
        WITH x AS (
            SELECT l.*, bool_and(flag_item_sintetico) OVER (PARTITION BY doc_id) AS so_sint
            FROM s_lin l
        ), y AS (
            SELECT x.*, sum(abs(vl_contabil)) OVER d AS sw, count(*) OVER d AS n,
                   row_number() OVER (PARTITION BY doc_id ORDER BY abs(vl_contabil) DESC, lid) AS rn
            FROM x WINDOW d AS (PARTITION BY doc_id)
        ), z AS (
            SELECT y.*, CASE WHEN sw > 0 THEN abs(vl_contabil) / sw ELSE 1.0 / n END AS sh FROM y
        ), w AS (
            SELECT z.*, CAST(round(coalesce(doc_pis, 0) * sh, 2) AS DECIMAL(18,2)) AS p0,
                   CAST(round(coalesce(doc_cofins, 0) * sh, 2) AS DECIMAL(18,2)) AS c0,
                   CAST(round(coalesce(doc_fcp_dest, 0) * sh, 2) AS DECIMAL(18,2)) AS fd0,
                   CAST(round(coalesce(doc_icms_dest, 0) * sh, 2) AS DECIMAL(18,2)) AS id0,
                   CAST(round(coalesce(doc_icms_rem, 0) * sh, 2) AS DECIMAL(18,2)) AS ir0
            FROM z
        )
        SELECT w.* EXCLUDE (vl_pis, vl_cofins),
               CASE WHEN so_sint AND doc_pis IS NOT NULL
                    THEN p0 + CASE WHEN rn = 1 THEN doc_pis - sum(p0) OVER dd ELSE 0 END ELSE vl_pis END AS vl_pis,
               CASE WHEN so_sint AND doc_cofins IS NOT NULL
                    THEN c0 + CASE WHEN rn = 1 THEN doc_cofins - sum(c0) OVER dd ELSE 0 END ELSE vl_cofins END AS vl_cofins,
               CASE WHEN doc_fcp_dest IS NOT NULL
                    THEN fd0 + CASE WHEN rn = 1 THEN doc_fcp_dest - sum(fd0) OVER dd ELSE 0 END END AS vl_fcp_uf_dest,
               CASE WHEN doc_icms_dest IS NOT NULL
                    THEN id0 + CASE WHEN rn = 1 THEN doc_icms_dest - sum(id0) OVER dd ELSE 0 END END AS vl_icms_uf_dest,
               CASE WHEN doc_icms_rem IS NOT NULL
                    THEN ir0 + CASE WHEN rn = 1 THEN doc_icms_rem - sum(ir0) OVER dd ELSE 0 END END AS vl_icms_uf_rem
        FROM w WINDOW dd AS (PARTITION BY doc_id)""")
    # carga final: participante, cadastro do item e de-para de códigos (0205 / COD_ANT_ITEM) do próprio arquivo
    ins = [info["nome"], info["uf"]]
    cur.execute(f"""INSERT INTO {FATO} BY NAME
        WITH part AS (
            SELECT p.cod_part, p.nome,
                   COALESCE(NULLIF(regexp_replace(coalesce(p.cnpj, ''), '\\D', '', 'g'), ''),
                            NULLIF(regexp_replace(coalesce(p.cpf, ''), '\\D', '', 'g'), ''),
                            'EXT:' || upper(trim(coalesce(p.nome, p.cod_part)))) AS dest,
                   CASE WHEN coalesce(p.cod_pais, '1058') NOT IN ('1058', '01058', '') THEN 'EX' ELSE u.uf END AS uf_dest
            FROM (SELECT DISTINCT ON (cod_part) * FROM x_sf_part ORDER BY cod_part) p
            LEFT JOIN ref_uf_ibge u ON u.cod = left(p.cod_mun, 2)),
        cat AS (SELECT DISTINCT ON (cod_item) * FROM x_sf_item_cad ORDER BY cod_item),
        n AS (
            SELECT l.*, COALESCE(p.dest, CASE WHEN l.cod_part IS NULL THEN '{SEM_PART}' END, 'PART:' || l.cod_part) AS dest,
                   p.nome AS nome_part, p.uf_dest,
                   c.descr_item AS c_descr, c.tipo_item AS c_tipo, c.cod_ncm AS c_ncm, c.ex_ipi AS c_ex, c.cest AS c_cest,
                   c.cod_barra AS c_barra, c.unid_inv AS c_unid
            FROM s_lin2 l
            LEFT JOIN part p ON p.cod_part = l.cod_part
            LEFT JOIN cat c ON c.cod_item = l.cod_item AND NOT l.flag_item_sintetico
        )
        SELECT n.competencia, n.cnpj_filial, CAST($1 AS VARCHAR) AS nome_filial, CAST($2 AS VARCHAR) AS uf_filial,
               left(n.cnpj_filial, 8) AS raiz_cnpj_filial, n.origem, n.reg_doc, n.file_id, n.doc_id, n.cod_part,
               n.dest AS cnpj_cpf_fornecedor,
               CASE WHEN length(n.dest) = 14 THEN left(n.dest, 8) ELSE n.dest END AS raiz_cnpj_fornecedor,
               coalesce(n.nome_part, CASE WHEN n.dest = '{SEM_PART}' THEN 'SEM PARTICIPANTE (CONSUMIDOR FINAL)' END)
                   AS razao_social_fornecedor,
               n.uf_dest AS uf_fornecedor, n.cod_mod, n.cod_sit, n.ind_emit, n.ser AS serie,
               n.num_doc, n.chave, n.dt_doc, n.dt_e_s, n.num_item, n.cod_item, n.cod_item AS cod_item_unificado,
               coalesce(n.c_ncm, '') || '|' || n.cod_item AS chave_item_global,
               coalesce(n.c_descr, CASE WHEN n.flag_item_sintetico THEN n.cod_item END) AS descr_item, n.descr_compl,
               n.c_tipo AS tipo_item, n.c_ncm AS cod_ncm, nullif(trim(n.c_ex), '') AS ex_tipi, n.c_cest AS cest,
               n.c_barra AS cod_barra, coalesce(n.unid, n.c_unid) AS unid, n.cfop, n.cod_nat, n.cst_icms, n.aliq_icms,
               n.cst_ipi, n.aliq_ipi, n.cst_pis, n.aliq_pis, n.cst_cofins, n.aliq_cofins, n.cod_cta, n.qtd, n.vl_item, n.vl_desc,
               n.vl_rateio_c190, n.vl_contabil, n.vl_bc_icms, n.vl_icms, n.vl_bc_icms_st, n.vl_icms_st, n.vl_fcp, n.vl_fcp_st,
               n.vl_fcp_ret, n.vl_fcp_uf_dest, n.vl_icms_uf_dest, n.vl_icms_uf_rem, n.vl_bc_ipi, n.vl_ipi, n.vl_bc_pis, n.vl_pis, n.vl_bc_cofins, n.vl_cofins,
               n.flag_item_sintetico, n.flag_sem_c190, n.file_id * 4294967296 + n.doc_id AS doc_key,
               CASE WHEN coalesce(n.vl_bc_icms, 0) > 0 THEN coalesce(n.vl_icms, 0) ELSE 0 END AS vl_icms_cbc,
               CASE WHEN coalesce(n.vl_bc_icms_st, 0) > 0 THEN coalesce(n.vl_icms_st, 0) ELSE 0 END AS vl_icms_st_cbc,
               CASE WHEN coalesce(n.vl_bc_ipi, 0) > 0 THEN coalesce(n.vl_ipi, 0) ELSE 0 END AS vl_ipi_cbc,
               CASE WHEN coalesce(n.vl_bc_pis, 0) > 0 THEN coalesce(n.vl_pis, 0) ELSE 0 END AS vl_pis_cbc,
               CASE WHEN coalesce(n.vl_bc_cofins, 0) > 0 THEN coalesce(n.vl_cofins, 0) ELSE 0 END AS vl_cofins_cbc
        FROM n""", ins)
    n = cur.execute("SELECT count(*) FROM s_lin2").fetchone()[0]   # mesmas linhas gravadas (sem varrer a base)
    # de-para de códigos de item (0205 e COD_ANT_ITEM do 0200) informado por este arquivo
    cur.execute("""INSERT INTO sf_depara
        SELECT DISTINCT ?, ?, ?, cod_ant, cod_atual FROM (
            SELECT cod_ant_item AS cod_ant, cod_item AS cod_atual FROM x_sf_item_hist
            UNION ALL SELECT cod_ant_item, cod_item FROM x_sf_item_cad
        ) WHERE cod_ant IS NOT NULL AND cod_atual IS NOT NULL AND cod_ant <> cod_atual""",
                [fid, info["cnpj"], info["competencia"]])
    # conferência nota a nota: soma das linhas x registros analíticos do próprio arquivo
    cur.execute(f"""INSERT INTO {CONF} BY NAME
        WITH a AS (SELECT doc_id, sum(vl_opr) AS opr, sum(coalesce(vl_bc_icms, 0)) AS bc, sum(coalesce(vl_icms, 0)) AS icms,
                          sum(coalesce(vl_icms_st, 0)) AS st, sum(coalesce(vl_ipi, 0)) AS ipi
                   FROM s_anal GROUP BY ALL),
             f AS (SELECT doc_id, sum(vl_contabil) AS opr, sum(coalesce(vl_bc_icms, 0)) AS bc,
                          sum(coalesce(vl_icms, 0)) AS icms, sum(coalesce(vl_icms_st, 0)) AS st, sum(coalesce(vl_ipi, 0)) AS ipi,
                          count(*) FILTER (WHERE NOT flag_item_sintetico) AS itens,
                          string_agg(DISTINCT cfop, ', ' ORDER BY cfop) AS cfops
                   FROM s_lin2 GROUP BY ALL)
        SELECT d.competencia, d.cnpj_filial, d.reg_doc, d.cod_mod, d.num_doc, d.ser AS serie, d.dt_doc, d.chave, f.cfops,
               f.itens, CAST(coalesce(a.opr, 0) AS DOUBLE) AS sped_valor, CAST(f.opr AS DOUBLE) AS rel_valor,
               CAST(coalesce(a.bc, 0) AS DOUBLE) AS sped_bc_icms, CAST(f.bc AS DOUBLE) AS rel_bc_icms,
               CAST(coalesce(a.icms, 0) AS DOUBLE) AS sped_icms, CAST(f.icms AS DOUBLE) AS rel_icms,
               CAST(coalesce(a.st, 0) AS DOUBLE) AS sped_icms_st, CAST(f.st AS DOUBLE) AS rel_icms_st,
               CAST(coalesce(a.ipi, 0) AS DOUBLE) AS sped_ipi, CAST(f.ipi AS DOUBLE) AS rel_ipi,
               a.doc_id IS NULL AS sem_analitico, d.file_id, d.doc_id
        FROM f JOIN s_doc d ON d.doc_id = f.doc_id
        LEFT JOIN a ON a.doc_id = f.doc_id""")
    for t in _TMP + tuple(f"x_{t}" for t in SCHEMAS):
        cur.execute(f"DROP TABLE IF EXISTS {t}")
    return int(n)


def apply_depara(cur, cnpjs: list[str]) -> list[str]:
    """Recalcula o de-para global de códigos de item (o mais recente vence) e aplica o 'Código Item Unificado' às linhas
    das filiais informadas. Devolve as competências alteradas (para atualizar as agregadas)."""
    cur.execute("""CREATE OR REPLACE TABLE dim_item_depara AS
        SELECT DISTINCT ON (d.cnpj_filial, d.cod_ant) d.cnpj_filial, d.cod_ant, d.cod_atual, d.competencia
        FROM sf_depara d JOIN sys_arquivos_importados a ON a.id_arquivo = d.file_id AND a.ativo
        ORDER BY d.cnpj_filial, d.cod_ant, d.competencia DESC""")
    if not cnpjs:
        return []
    cur.execute("CREATE OR REPLACE TEMP TABLE _dp_cnpj AS SELECT unnest(?::VARCHAR[]) AS cnpj", [cnpjs])
    cur.execute(f"""CREATE OR REPLACE TEMP TABLE _dp_new AS
        SELECT f.rowid AS rid, f.competencia, coalesce(dp.cod_atual, f.cod_item) AS novo
        FROM {FATO} f
        LEFT JOIN dim_item_depara dp ON dp.cnpj_filial = f.cnpj_filial AND dp.cod_ant = f.cod_item
        WHERE f.cnpj_filial IN (SELECT cnpj FROM _dp_cnpj) AND NOT f.flag_item_sintetico
          AND f.cod_item_unificado IS DISTINCT FROM coalesce(dp.cod_atual, f.cod_item)""")
    comps = [r[0] for r in cur.execute("SELECT DISTINCT competencia FROM _dp_new").fetchall()]
    if comps:
        cur.execute(f"""UPDATE {FATO} SET cod_item_unificado = n.novo,
                            chave_item_global = coalesce(cod_ncm, '') || '|' || n.novo
                        FROM _dp_new n WHERE {FATO}.rowid = n.rid""")
    cur.execute("DROP TABLE IF EXISTS _dp_new")
    cur.execute("DROP TABLE IF EXISTS _dp_cnpj")
    return comps


def conferencia(db, limit: int = 1000) -> dict:
    """Resumo por competência/filial e notas em que a soma das linhas não bate com os analíticos (tolerância R$ 0,01)."""
    diff = ("abs(rel_valor - sped_valor) > 0.01 OR abs(rel_bc_icms - sped_bc_icms) > 0.01 OR abs(rel_icms - sped_icms) > 0.01 "
            "OR abs(rel_icms_st - sped_icms_st) > 0.01 OR abs(rel_ipi - sped_ipi) > 0.01")
    resumo = db.query(f"""SELECT competencia, cnpj_filial, count(*) AS notas, count(*) FILTER (WHERE itens > 0) AS notas_com_itens,
            sum(sped_valor) AS sped_valor, sum(rel_valor) AS rel_valor, sum(sped_icms) AS sped_icms, sum(rel_icms) AS rel_icms,
            sum(sped_ipi) AS sped_ipi, sum(rel_ipi) AS rel_ipi, count(*) FILTER (WHERE {diff}) AS notas_com_diferenca
        FROM {CONF} GROUP BY ALL ORDER BY competencia, cnpj_filial""")
    docs = db.query(f"SELECT * EXCLUDE (file_id, doc_id) FROM {CONF} WHERE {diff} "
                    f"ORDER BY abs(rel_valor - sped_valor) + abs(rel_icms - sped_icms) DESC LIMIT {int(limit)}")
    n = int(db.scalar(f"SELECT count(*) FROM {CONF} WHERE {diff}") or 0)
    return {"resumo": resumo, "docs": docs, "divergentes": n, "notas": int(db.scalar(f"SELECT count(*) FROM {CONF}") or 0)}
