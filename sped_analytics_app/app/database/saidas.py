"""Base de SAÍDAS do SPED Fiscal (EFD ICMS/IPI) para o Relatório dinâmico.

Fonte: as linhas originais guardadas na importação (sf_linhas) — não exige reimportar. Documentos com IND_OPER = 1
(C100, C500, D100, D500, D700), exceto COD_SIT 02/03/04/05. A tabela `fato_saidas` tem as mesmas colunas da fato de
entradas, para que dimensões, valores, filtros e o relatório funcionem igual.

Regras (as mesmas das entradas, sem cruzamento com a EFD-Contribuições):
  * com C170: uma linha por item; base = VL_ITEM − VL_DESC + ICMS-ST + IPI; a diferença para o VL_OPR do C190 de
    mesmo CST + CFOP + alíquota é rateada pelo VL_ITEM (centavos no maior item) — o total fecha com o C190;
  * sem C170 (regra geral da NF-e/NFC-e de emissão própria, que só tem C190): uma linha por registro analítico
    (C190, C590, D190, D590, D730), com os valores dele; sem item, NCM ou EX TIPI;
  * FCP: C191 do C190, rateado como o valor;
  * PIS/COFINS: do C170 quando há item; sem item, o VL_PIS/VL_COFINS do documento (C100, C500, D500, D700) rateado
    entre as linhas analíticas pelo valor (sem base: não entram na alíquota média);
  * destinatário = participante do documento (0150 do próprio arquivo); NFC-e sem participante = "SEM PARTICIPANTE".
Valores que só fazem sentido nas entradas (tributos recuperáveis, custo líquido, status/nível da EFD) ficam vazios.
"""
from __future__ import annotations

import threading
import time

from app import config
from app.database import aggregates
from app.parser import catalog

SAIDAS = "fato_saidas"
CONF = "fato_saidas_conf"   # conferência nota a nota com os analíticos do arquivo
VERSION = "1"            # altere ao mudar a lógica desta base
DOC_REGS = ("C100", "C500", "D100", "D500", "D700")
ANAL_REGS = ("C190", "C590", "D190", "D590", "D730")
SEM_PART = "SEM PARTICIPANTE"


def _p(reg: str, field: str) -> int | None:
    """Posição do campo em string_split(linha, '|') (1 = vazio antes do primeiro '|', 2 = REG)."""
    lay = catalog.LAYOUTS["ICMS_IPI"].get(reg) or []
    return lay.index(field) + 2 if field in lay else None


def _pick(regs, field: str, alias: str = "f", alias_reg: str = "reg") -> str:
    whens = [f"WHEN '{r}' THEN {alias}[{_p(r, field)}]" for r in regs if _p(r, field)]
    return f"nullif(CASE {alias_reg} {' '.join(whens)} END, '')" if whens else "NULL"


def _num(expr: str) -> str:
    return f"TRY_CAST(replace({expr}, ',', '.') AS DECIMAL(18,6))"


def _dt(expr: str) -> str:
    return f"CAST(TRY_STRPTIME({expr}, '%d%m%Y') AS DATE)"


def _signature(db) -> str:
    cur = db.cursor()   # cursor próprio: a API atende várias requisições em paralelo
    try:
        rows = cur.execute(
            "SELECT a.id_arquivo FROM sys_arquivos_importados a WHERE a.ativo AND a.tipo_sped = 'ICMS_IPI' "
            "AND EXISTS (SELECT 1 FROM linhas_contagem c WHERE c.file_id = a.id_arquivo) ORDER BY 1").fetchall()
    finally:
        cur.close()
    return f"{VERSION}|{aggregates.FATO_VERSION}|" + ",".join(str(r[0]) for r in rows)


def status(db) -> dict:
    """Arquivos do SPED Fiscal sem linhas originais (as saídas deles não aparecem até serem indexados)."""
    n = db.scalar("SELECT count(*) FROM sys_arquivos_importados a WHERE a.ativo AND a.tipo_sped = 'ICMS_IPI' "
                  "AND NOT EXISTS (SELECT 1 FROM linhas_contagem c WHERE c.file_id = a.id_arquivo)")
    return {"sem_linhas": int(n)}


def _is_current(cur, sig: str) -> bool:
    cur.execute("CREATE TABLE IF NOT EXISTS sys_meta (chave VARCHAR PRIMARY KEY, valor VARCHAR)")
    old = cur.execute("SELECT valor FROM sys_meta WHERE chave = 'saidas_sig'").fetchone()
    exists = cur.execute("SELECT count(*) FROM information_schema.tables WHERE table_name IN (?, ?)",
                         [SAIDAS, CONF]).fetchone()[0] == 2
    return bool(exists and old and old[0] == sig)


# Montagem em segundo plano (usada pela interface): a requisição nunca fica presa esperando a montagem.
# failed_sig: assinatura dos arquivos quando a última montagem falhou — com os mesmos arquivos, não recomeça sozinha
# (antes, cada consulta da tela recomeçava a montagem do zero, em ciclo); recomeça com "Tentar novamente" (retry)
# ou quando entram/saem arquivos.
_BG = {"running": False, "frac": 0.0, "msg": "", "error": None, "failed_sig": None}
_BG_LOCK = threading.Lock()


def request(db) -> dict:
    """Situação da base de saídas sem bloquear: {ready} ou {ready: False, building, frac, msg, error}.
    Se estiver desatualizada e nada estiver rodando, inicia a montagem em segundo plano."""
    sig = _signature(db)
    cur = db.cursor()
    try:
        if _is_current(cur, sig):
            return {"ready": True}
    finally:
        cur.close()
    with _BG_LOCK:
        if _BG["running"]:
            return {"ready": False, "building": True, "frac": _BG["frac"], "msg": _BG["msg"], "error": None}
        if getattr(db, "busy", False):
            # importação (ou outra operação longa) em andamento: espera terminar para montar uma vez só
            return {"ready": False, "building": True, "frac": 0.0, "error": None,
                    "msg": "Aguardando a importação/operação em andamento terminar…"}
        if _BG["error"] and _BG["failed_sig"] == sig:
            return {"ready": False, "building": False, "frac": 0.0, "msg": "", "error": _BG["error"]}
        _BG.update(running=True, frac=0.0, msg="Aguardando outra operação terminar…", error=None, failed_sig=None)
        threading.Thread(target=_background, args=(db,), daemon=True, name="saidas").start()
        return {"ready": False, "building": True, "frac": 0.0, "msg": _BG["msg"], "error": None}


def retry() -> None:
    """Libera uma nova tentativa depois de uma falha (botão "Tentar novamente")."""
    with _BG_LOCK:
        if not _BG["running"]:
            _BG.update(error=None, failed_sig=None)


def _background(db) -> None:
    def prog(msg: str, frac: float) -> None:
        _BG.update(msg=msg, frac=round(frac, 3))
    try:
        ensure(db, prog)
    except Exception as e:  # noqa: BLE001
        try:
            failed = _signature(db)
        except Exception:  # noqa: BLE001
            failed = None
        _BG.update(error=f"{type(e).__name__}: {e}", failed_sig=failed)
    finally:
        with _BG_LOCK:
            _BG["running"] = False


def ensure(db, progress=None) -> dict:
    """Garante a base de saídas atualizada (refaz só quando os arquivos mudam). Devolve {linhas, segundos, refeita}.
    Bloqueia até terminar (a interface usa `request`, que monta em segundo plano).

    A assinatura dos arquivos é lida DEPOIS de obter o write_lock: lida antes, uma importação concluída durante a
    espera entrava na base, mas não na assinatura gravada — a base pronta era tida como desatualizada e montada de
    novo (inclusive ao reabrir o programa)."""
    with db.write_lock:
        cur = db.cursor()
        try:
            sig = _signature(db)
            if _is_current(cur, sig):
                return {"refeita": False}
            t0 = time.perf_counter()
            _build(cur, progress)
            cur.execute("INSERT OR REPLACE INTO sys_meta VALUES ('saidas_sig', ?)", [sig])
            try:
                cur.execute("CHECKPOINT")   # grava no arquivo do banco já (o WAL também garante; isto só adianta)
            except Exception:  # noqa: BLE001 — outra leitura em andamento: o dado já está confirmado no WAL
                pass
            if progress:
                progress("Concluído", 1.0)
            n = cur.execute(f"SELECT count(*) FROM {SAIDAS}").fetchone()[0]
            return {"refeita": True, "linhas": int(n), "segundos": round(time.perf_counter() - t0, 2)}
        finally:
            cur.close()


def conferencia(db, limit: int = 1000) -> dict:
    """Resumo por competência/filial e notas em que a soma das linhas não bate com os analíticos (tolerância R$ 0,01)."""
    ensure(db)
    diff = ("abs(rel_valor - sped_valor) > 0.01 OR abs(rel_bc_icms - sped_bc_icms) > 0.01 OR abs(rel_icms - sped_icms) > 0.01 "
            "OR abs(rel_icms_st - sped_icms_st) > 0.01 OR abs(rel_ipi - sped_ipi) > 0.01")
    resumo = db.query(f"""SELECT competencia, cnpj_filial, count(*) AS notas, count(*) FILTER (WHERE itens > 0) AS notas_com_itens,
            sum(sped_valor) AS sped_valor, sum(rel_valor) AS rel_valor, sum(sped_icms) AS sped_icms, sum(rel_icms) AS rel_icms,
            sum(sped_ipi) AS sped_ipi, sum(rel_ipi) AS rel_ipi, count(*) FILTER (WHERE {diff}) AS notas_com_diferenca
        FROM {CONF} GROUP BY ALL ORDER BY competencia, cnpj_filial""")
    docs = db.query(f"SELECT * EXCLUDE (file_id, doc_line) FROM {CONF} WHERE {diff} "
                    f"ORDER BY abs(rel_valor - sped_valor) + abs(rel_icms - sped_icms) DESC LIMIT {int(limit)}")
    n = int(db.scalar(f"SELECT count(*) FROM {CONF} WHERE {diff}") or 0)
    return {"resumo": resumo, "docs": docs, "divergentes": n,
            "notas": int(db.scalar(f"SELECT count(*) FROM {CONF}") or 0)}


def drop(db) -> None:
    with db.write_lock:
        cur = db.cursor()
        try:
            cur.execute(f"DROP TABLE IF EXISTS {SAIDAS}")
            cur.execute(f"DROP TABLE IF EXISTS {CONF}")
            cur.execute("DELETE FROM sys_meta WHERE chave = 'saidas_sig'")
        finally:
            cur.close()


def _build(cur, progress=None) -> None:
    sit = ", ".join(f"'{c}'" for c in config.COD_SIT_EXCLUIDOS)
    docs_in = ", ".join(f"'{r}'" for r in DOC_REGS)
    anal_in = ", ".join(f"'{r}'" for r in ANAL_REGS)
    chave = (f"coalesce({_pick(DOC_REGS, 'CHV_NFE')}, {_pick(DOC_REGS, 'CHV_CTE')}, {_pick(DOC_REGS, 'CHV_DOCE')})")
    dt_es = f"coalesce({_pick(DOC_REGS, 'DT_E_S')}, {_pick(DOC_REGS, 'DT_A_P')})"
    c170 = lambda fld: "nullif(f[%d], '')" % _p("C170", fld)  # noqa: E731
    fcp_op = _num("nullif(c.f[%d], '')" % _p("C191", "VL_FCP_OP"))
    fcp_st = _num("nullif(c.f[%d], '')" % _p("C191", "VL_FCP_ST"))
    sqls = [
        f"DROP TABLE IF EXISTS {SAIDAS}",
        f"CREATE TABLE {SAIDAS} AS SELECT * FROM {aggregates.FATO} WHERE FALSE",
        # documentos de saída
        f"""CREATE OR REPLACE TEMP TABLE s_doc AS
        WITH l AS (
            SELECT l.file_id, l.line_no, l.reg, string_split(l.linha, '|') AS f
            FROM sf_linhas l JOIN sys_arquivos_importados a ON a.id_arquivo = l.file_id AND a.ativo
                 AND a.tipo_sped = 'ICMS_IPI'
            WHERE l.reg IN ({docs_in})
              AND EXISTS (SELECT 1 FROM linhas_contagem c WHERE c.file_id = l.file_id)
        )
        SELECT l.file_id, l.line_no AS doc_line, l.reg AS reg_doc, a.competencia, a.cnpj AS cnpj_filial,
               {_pick(DOC_REGS, 'IND_EMIT')} AS ind_emit, {_pick(DOC_REGS, 'COD_PART')} AS cod_part,
               {_pick(DOC_REGS, 'COD_MOD')} AS cod_mod, {_pick(DOC_REGS, 'COD_SIT')} AS cod_sit,
               {_pick(DOC_REGS, 'SER')} AS ser, {_pick(DOC_REGS, 'NUM_DOC')} AS num_doc, {chave} AS chave,
               {_dt(_pick(DOC_REGS, 'DT_DOC'))} AS dt_doc, {_dt(dt_es)} AS dt_e_s,
               {_num(_pick(DOC_REGS, 'VL_PIS'))} AS doc_pis, {_num(_pick(DOC_REGS, 'VL_COFINS'))} AS doc_cofins
        FROM l JOIN sys_arquivos_importados a ON a.id_arquivo = l.file_id
        WHERE {_pick(DOC_REGS, 'IND_OPER')} = '1' AND coalesce({_pick(DOC_REGS, 'COD_SIT')}, '00') NOT IN ({sit})""",
        # filhos dos documentos de saída
        f"""CREATE OR REPLACE TEMP TABLE s_child AS
        SELECT l.file_id, l.line_no, l.doc_line, l.reg, string_split(l.linha, '|') AS f
        FROM sf_linhas l JOIN s_doc d ON d.file_id = l.file_id AND d.doc_line = l.doc_line
        WHERE l.reg IN ('C170', 'C191', {anal_in}) AND l.line_no <> l.doc_line""",
        # itens (C170)
        f"""CREATE OR REPLACE TEMP TABLE s_item AS
        SELECT file_id, doc_line, line_no, TRY_CAST({c170('NUM_ITEM')} AS BIGINT) AS num_item, {c170('COD_ITEM')} AS cod_item,
               {c170('DESCR_COMPL')} AS descr_compl, {_num(c170('QTD'))} AS qtd, {c170('UNID')} AS unid,
               coalesce({_num(c170('VL_ITEM'))}, 0) AS vl_item, coalesce({_num(c170('VL_DESC'))}, 0) AS vl_desc,
               {c170('CST_ICMS')} AS cst_icms, {c170('CFOP')} AS cfop, {c170('COD_NAT')} AS cod_nat,
               {_num(c170('VL_BC_ICMS'))} AS vl_bc_icms, {_num(c170('ALIQ_ICMS'))} AS aliq_icms,
               {_num(c170('VL_ICMS'))} AS vl_icms, {_num(c170('VL_BC_ICMS_ST'))} AS vl_bc_icms_st,
               {_num(c170('VL_ICMS_ST'))} AS vl_icms_st, {c170('CST_IPI')} AS cst_ipi, {_num(c170('VL_BC_IPI'))} AS vl_bc_ipi,
               {_num(c170('ALIQ_IPI'))} AS aliq_ipi, {_num(c170('VL_IPI'))} AS vl_ipi, {c170('CST_PIS')} AS cst_pis,
               {_num(c170('VL_BC_PIS'))} AS vl_bc_pis, {_num(c170('ALIQ_PIS'))} AS aliq_pis, {_num(c170('VL_PIS'))} AS vl_pis,
               {c170('CST_COFINS')} AS cst_cofins, {_num(c170('VL_BC_COFINS'))} AS vl_bc_cofins,
               {_num(c170('ALIQ_COFINS'))} AS aliq_cofins, {_num(c170('VL_COFINS'))} AS vl_cofins, {c170('COD_CTA')} AS cod_cta
        FROM s_child WHERE reg = 'C170'""",
        # analíticos + FCP do C191 (filho do C190 imediatamente anterior)
        f"""CREATE OR REPLACE TEMP TABLE s_anal AS
        WITH a AS (
            SELECT file_id, doc_line, line_no, reg, {_pick(ANAL_REGS, 'CST_ICMS')} AS cst_icms, {_pick(ANAL_REGS, 'CFOP')} AS cfop,
                   {_num(_pick(ANAL_REGS, 'ALIQ_ICMS'))} AS aliq_icms, coalesce({_num(_pick(ANAL_REGS, 'VL_OPR'))}, 0) AS vl_opr,
                   {_num(_pick(ANAL_REGS, 'VL_BC_ICMS'))} AS vl_bc_icms, {_num(_pick(ANAL_REGS, 'VL_ICMS'))} AS vl_icms,
                   {_num(_pick(ANAL_REGS, 'VL_BC_ICMS_ST'))} AS vl_bc_icms_st, {_num(_pick(ANAL_REGS, 'VL_ICMS_ST'))} AS vl_icms_st,
                   {_num(_pick(ANAL_REGS, 'VL_IPI'))} AS vl_ipi
            FROM s_child WHERE reg IN ({anal_in})
        ), fcp AS (
            SELECT c.file_id, c.doc_line, c.line_no, {fcp_op} AS fcp_op, {fcp_st} AS fcp_st
            FROM s_child c WHERE c.reg = 'C191'
        ), fl AS (
            SELECT p.file_id, p.anal_line, sum(fcp.fcp_op) AS fcp_op, sum(fcp.fcp_st) AS fcp_st
            FROM fcp ASOF JOIN (SELECT file_id, line_no AS anal_line FROM a WHERE reg = 'C190') p
                 ON p.file_id = fcp.file_id AND fcp.line_no >= p.anal_line
            GROUP BY ALL
        )
        SELECT a.file_id, a.doc_line, a.reg, coalesce(a.cst_icms, '') AS cst_k, coalesce(a.cfop, '') AS cfop_k,
               round(coalesce(a.aliq_icms, 0), 2) AS aliq_k, min(a.line_no) AS anal_id, max(a.cst_icms) AS cst_icms,
               max(a.cfop) AS cfop, max(a.aliq_icms) AS aliq_icms, sum(a.vl_opr) AS vl_opr, sum(a.vl_bc_icms) AS vl_bc_icms,
               sum(a.vl_icms) AS vl_icms, sum(a.vl_bc_icms_st) AS vl_bc_icms_st, sum(a.vl_icms_st) AS vl_icms_st,
               sum(a.vl_ipi) AS vl_ipi, sum(fl.fcp_op) AS fcp_op, sum(fl.fcp_st) AS fcp_st
        FROM a LEFT JOIN fl ON fl.file_id = a.file_id AND fl.anal_line = a.line_no
        GROUP BY a.file_id, a.doc_line, a.reg, cst_k, cfop_k, aliq_k""",
        # rateio dos itens contra o analítico (mesma regra das entradas)
        """CREATE OR REPLACE TEMP TABLE s_item_r AS
        WITH b AS (
            SELECT i.*, coalesce(i.cst_icms, '') AS cst_k, coalesce(i.cfop, '') AS cfop_k,
                   round(coalesce(i.aliq_icms, 0), 2) AS aliq_k,
                   CAST(i.vl_item - i.vl_desc + coalesce(i.vl_icms_st, 0) + coalesce(i.vl_ipi, 0) AS DECIMAL(18,2)) AS base,
                   abs(i.vl_item) AS w
            FROM s_item i
        ), g AS (
            SELECT b.*, a.anal_id, a.vl_opr, a.fcp_op, a.fcp_st,
                   sum(b.base) OVER k AS sum_base, sum(b.w) OVER k AS sum_w, count(*) OVER k AS n_k,
                   row_number() OVER (PARTITION BY b.file_id, b.doc_line, b.cst_k, b.cfop_k, b.aliq_k
                                      ORDER BY b.w DESC, b.num_item) AS rn
            FROM b LEFT JOIN s_anal a ON a.reg = 'C190' AND a.file_id = b.file_id AND a.doc_line = b.doc_line
                 AND a.cst_k = b.cst_k AND a.cfop_k = b.cfop_k AND a.aliq_k = b.aliq_k
            WINDOW k AS (PARTITION BY b.file_id, b.doc_line, b.cst_k, b.cfop_k, b.aliq_k)
        ), s AS (
            SELECT g.*, CASE WHEN sum_w > 0 THEN w / sum_w ELSE 1.0 / n_k END AS share,
                   CAST(coalesce(vl_opr, 0) - sum_base AS DECIMAL(18,2)) AS diff
            FROM g
        ), r AS (
            SELECT s.*, CAST(round(diff * share, 2) AS DECIMAL(18,2)) AS a_diff,
                   CAST(round(coalesce(fcp_op, 0) * share, 2) AS DECIMAL(18,2)) AS a_fcp,
                   CAST(round(coalesce(fcp_st, 0) * share, 2) AS DECIMAL(18,2)) AS a_fcpst
            FROM s
        )
        SELECT r.*,
               CASE WHEN anal_id IS NULL THEN 0 ELSE a_diff + CASE WHEN rn = 1 THEN diff - sum(a_diff) OVER k2 ELSE 0 END END
                   AS vl_rateio,
               CASE WHEN anal_id IS NULL OR fcp_op IS NULL THEN NULL
                    ELSE a_fcp + CASE WHEN rn = 1 THEN fcp_op - sum(a_fcp) OVER k2 ELSE 0 END END AS vl_fcp,
               CASE WHEN anal_id IS NULL OR fcp_st IS NULL THEN NULL
                    ELSE a_fcpst + CASE WHEN rn = 1 THEN fcp_st - sum(a_fcpst) OVER k2 ELSE 0 END END AS vl_fcp_st
        FROM r WINDOW k2 AS (PARTITION BY file_id, doc_line, cst_k, cfop_k, aliq_k)""",
        # linhas: itens + analíticos sem item
        """CREATE OR REPLACE TEMP TABLE s_lin AS
        SELECT d.*, 'SF_C170_SAIDA' AS origem, r.num_item, r.cod_item, r.descr_compl, r.qtd, r.unid, r.vl_item, r.vl_desc,
               r.vl_rateio AS vl_rateio_c190, CAST(r.base + r.vl_rateio AS DECIMAL(18,2)) AS vl_contabil, r.cst_icms, r.cfop,
               r.cod_nat, r.aliq_icms, r.vl_bc_icms, r.vl_icms, r.vl_bc_icms_st, r.vl_icms_st, r.vl_fcp, r.vl_fcp_st,
               r.cst_ipi, r.aliq_ipi, r.vl_bc_ipi, r.vl_ipi, r.cst_pis, r.aliq_pis, r.vl_bc_pis, r.vl_pis, r.cst_cofins,
               r.aliq_cofins, r.vl_bc_cofins, r.vl_cofins, r.cod_cta, FALSE AS flag_item_sintetico, r.anal_id IS NULL AS flag_sem_c190
        FROM s_item_r r JOIN s_doc d ON d.file_id = r.file_id AND d.doc_line = r.doc_line
        UNION ALL BY NAME
        SELECT d.*, 'SF_' || a.reg || '_SINTETICO_SAIDA' AS origem, NULL::BIGINT AS num_item,
               CASE WHEN a.reg = 'C190' THEN '{{ITEM_SINT}}' ELSE coalesce(m.cod_item, '_SERVICO_' || d.reg_doc || '_') END AS cod_item,
               NULL AS descr_compl, NULL AS qtd, NULL AS unid,
               CAST(a.vl_opr AS DECIMAL(18,2)) AS vl_item, 0 AS vl_desc, 0 AS vl_rateio_c190,
               CAST(a.vl_opr AS DECIMAL(18,2)) AS vl_contabil, a.cst_icms, a.cfop, NULL AS cod_nat, a.aliq_icms,
               a.vl_bc_icms, a.vl_icms, a.vl_bc_icms_st, a.vl_icms_st, a.fcp_op AS vl_fcp, a.fcp_st AS vl_fcp_st,
               NULL AS cst_ipi, NULL AS aliq_ipi, NULL AS vl_bc_ipi, a.vl_ipi, NULL AS cst_pis, NULL AS aliq_pis,
               NULL AS vl_bc_pis, NULL AS vl_pis, NULL AS cst_cofins, NULL AS aliq_cofins, NULL AS vl_bc_cofins,
               NULL AS vl_cofins, NULL AS cod_cta, TRUE AS flag_item_sintetico, FALSE AS flag_sem_c190
        FROM s_anal a JOIN s_doc d ON d.file_id = a.file_id AND d.doc_line = a.doc_line
        LEFT JOIN ref_item_sintetico m ON m.cod_mod = d.cod_mod
        WHERE a.reg <> 'C190' OR NOT EXISTS (SELECT 1 FROM s_item_r r WHERE r.file_id = a.file_id
                                             AND r.doc_line = a.doc_line AND r.anal_id = a.anal_id)""".replace(
            "{{ITEM_SINT}}", config.ITEM_SINTETICO_C190),
        # PIS/COFINS do documento rateado entre as linhas sem item (documentos sem nenhum C170)
        """CREATE OR REPLACE TEMP TABLE s_lin2 AS
        WITH x AS (
            SELECT l.*, row_number() OVER () AS lid,
                   bool_and(flag_item_sintetico) OVER (PARTITION BY file_id, doc_line) AS so_sint
            FROM s_lin l
        ), y AS (
            SELECT x.*, sum(abs(vl_contabil)) OVER d AS sw, count(*) OVER d AS n,
                   row_number() OVER (PARTITION BY file_id, doc_line ORDER BY abs(vl_contabil) DESC, lid) AS rn
            FROM x WINDOW d AS (PARTITION BY file_id, doc_line)
        ), z AS (
            SELECT y.*, CASE WHEN sw > 0 THEN abs(vl_contabil) / sw ELSE 1.0 / n END AS sh FROM y
        ), w AS (
            SELECT z.*, CAST(round(coalesce(doc_pis, 0) * sh, 2) AS DECIMAL(18,2)) AS p0,
                   CAST(round(coalesce(doc_cofins, 0) * sh, 2) AS DECIMAL(18,2)) AS c0
            FROM z
        )
        SELECT w.* EXCLUDE (vl_pis, vl_cofins),
               CASE WHEN so_sint AND doc_pis IS NOT NULL
                    THEN p0 + CASE WHEN rn = 1 THEN doc_pis - sum(p0) OVER dd ELSE 0 END ELSE vl_pis END AS vl_pis,
               CASE WHEN so_sint AND doc_cofins IS NOT NULL
                    THEN c0 + CASE WHEN rn = 1 THEN doc_cofins - sum(c0) OVER dd ELSE 0 END ELSE vl_cofins END AS vl_cofins
        FROM w WINDOW dd AS (PARTITION BY file_id, doc_line)""",
        # carga final com dimensões resolvidas (mesmas colunas da fato de entradas)
        f"""INSERT INTO {SAIDAS} BY NAME
        WITH part AS (SELECT DISTINCT ON (file_id, cod_part) * FROM sf_part ORDER BY file_id, cod_part),
        cat AS (SELECT DISTINCT ON (file_id, cod_item) * FROM sf_item_cad ORDER BY file_id, cod_item),
        n AS (
            SELECT l.*, COALESCE(NULLIF(regexp_replace(coalesce(p.cnpj, ''), '\\D', '', 'g'), ''),
                                 NULLIF(regexp_replace(coalesce(p.cpf, ''), '\\D', '', 'g'), ''),
                                 CASE WHEN p.cod_part IS NOT NULL THEN 'EXT:' || upper(trim(coalesce(p.nome, p.cod_part))) END,
                                 CASE WHEN l.cod_part IS NULL THEN '{SEM_PART}' END,
                                 'PART:' || l.cod_part) AS forn, p.nome AS nome_part,
                   c.descr_item AS c_descr, c.tipo_item AS c_tipo, c.cod_ncm AS c_ncm, c.ex_ipi AS c_ex, c.cest AS c_cest,
                   c.cod_barra AS c_barra, c.unid_inv AS c_unid
            FROM s_lin2 l
            LEFT JOIN part p ON p.file_id = l.file_id AND p.cod_part = l.cod_part
            LEFT JOIN cat c ON c.file_id = l.file_id AND c.cod_item = l.cod_item AND NOT l.flag_item_sintetico
        )
        SELECT n.competencia, n.cnpj_filial, df.nome_filial, df.uf_filial, df.raiz_cnpj AS raiz_cnpj_filial, n.origem,
               n.reg_doc, n.file_id AS file_id_sf, n.doc_line AS doc_id, n.cod_part, n.forn AS cnpj_cpf_fornecedor,
               CASE WHEN length(n.forn) = 14 THEN left(n.forn, 8) ELSE n.forn END AS raiz_cnpj_fornecedor,
               coalesce(fo.razao_social, n.nome_part, CASE WHEN n.forn = '{SEM_PART}' THEN 'SEM PARTICIPANTE (CONSUMIDOR FINAL)' END)
                   AS razao_social_fornecedor,
               n.nome_part AS nome_part_na_data, fo.uf AS uf_fornecedor, n.cod_mod, n.cod_sit, n.ind_emit, n.ser AS serie,
               n.num_doc, n.chave, n.dt_doc, n.dt_e_s, n.num_item, n.cod_item, coalesce(dp.cod_atual, n.cod_item) AS cod_item_unificado,
               coalesce(n.c_ncm, '') || '|' || coalesce(dp.cod_atual, n.cod_item) AS chave_item_global,
               coalesce(n.c_descr, CASE WHEN n.flag_item_sintetico THEN n.cod_item END) AS descr_item, n.descr_compl,
               n.c_tipo AS tipo_item, n.c_ncm AS cod_ncm, nullif(trim(n.c_ex), '') AS ex_tipi, n.c_cest AS cest,
               n.c_barra AS cod_barra, coalesce(n.unid, n.c_unid) AS unid, n.cfop, n.cod_nat, n.cst_icms, n.aliq_icms,
               n.cst_ipi, n.aliq_ipi, n.cst_pis, n.aliq_pis, n.cst_cofins, n.aliq_cofins, n.cod_cta, n.qtd, n.vl_item, n.vl_desc,
               n.vl_rateio_c190, n.vl_contabil, n.vl_bc_icms, n.vl_icms, n.vl_bc_icms_st, n.vl_icms_st, n.vl_fcp, n.vl_fcp_st,
               n.vl_bc_ipi, n.vl_ipi, n.vl_bc_pis, n.vl_pis, n.vl_bc_cofins, n.vl_cofins,
               n.flag_item_sintetico, n.flag_sem_c190, n.file_id * 4294967296 + n.doc_line AS doc_key,
               CASE WHEN coalesce(n.vl_bc_icms, 0) > 0 THEN coalesce(n.vl_icms, 0) ELSE 0 END AS vl_icms_cbc,
               CASE WHEN coalesce(n.vl_bc_icms_st, 0) > 0 THEN coalesce(n.vl_icms_st, 0) ELSE 0 END AS vl_icms_st_cbc,
               CASE WHEN coalesce(n.vl_bc_ipi, 0) > 0 THEN coalesce(n.vl_ipi, 0) ELSE 0 END AS vl_ipi_cbc,
               CASE WHEN coalesce(n.vl_bc_pis, 0) > 0 THEN coalesce(n.vl_pis, 0) ELSE 0 END AS vl_pis_cbc,
               CASE WHEN coalesce(n.vl_bc_cofins, 0) > 0 THEN coalesce(n.vl_cofins, 0) ELSE 0 END AS vl_cofins_cbc
        FROM n
        LEFT JOIN dim_filial df ON df.cnpj_filial = n.cnpj_filial
        LEFT JOIN dim_fornecedor fo ON fo.cnpj_cpf = n.forn
        LEFT JOIN dim_item_depara dp ON dp.cnpj_filial = n.cnpj_filial AND dp.cod_ant = n.cod_item
        ORDER BY n.competencia, n.cnpj_filial, n.forn, n.cod_item""",
    ]
    # Conferência nota a nota: soma das linhas do relatório x registros analíticos do próprio arquivo (C190/C590/...).
    # Diferença aparece quando o arquivo tem C170 que não fecha com o C190 (ou nota sem analítico).
    sqls.append(f"""CREATE OR REPLACE TABLE {CONF} AS
        WITH a AS (SELECT file_id, doc_line, sum(vl_opr) AS opr, sum(coalesce(vl_bc_icms, 0)) AS bc, sum(coalesce(vl_icms, 0)) AS icms,
                          sum(coalesce(vl_icms_st, 0)) AS st, sum(coalesce(vl_ipi, 0)) AS ipi
                   FROM s_anal GROUP BY ALL),
             f AS (SELECT file_id_sf AS file_id, doc_id AS doc_line, sum(vl_contabil) AS opr, sum(coalesce(vl_bc_icms, 0)) AS bc,
                          sum(coalesce(vl_icms, 0)) AS icms, sum(coalesce(vl_icms_st, 0)) AS st, sum(coalesce(vl_ipi, 0)) AS ipi,
                          count(*) FILTER (WHERE NOT flag_item_sintetico) AS itens,
                          string_agg(DISTINCT cfop, ', ' ORDER BY cfop) AS cfops
                   FROM {SAIDAS} GROUP BY ALL)
        SELECT d.competencia, d.cnpj_filial, d.reg_doc, d.cod_mod, d.num_doc, d.ser AS serie, d.dt_doc, d.chave, f.cfops,
               f.itens, CAST(coalesce(a.opr, 0) AS DOUBLE) AS sped_valor, CAST(f.opr AS DOUBLE) AS rel_valor,
               CAST(coalesce(a.bc, 0) AS DOUBLE) AS sped_bc_icms, CAST(f.bc AS DOUBLE) AS rel_bc_icms,
               CAST(coalesce(a.icms, 0) AS DOUBLE) AS sped_icms, CAST(f.icms AS DOUBLE) AS rel_icms,
               CAST(coalesce(a.st, 0) AS DOUBLE) AS sped_icms_st, CAST(f.st AS DOUBLE) AS rel_icms_st,
               CAST(coalesce(a.ipi, 0) AS DOUBLE) AS sped_ipi, CAST(f.ipi AS DOUBLE) AS rel_ipi,
               a.file_id IS NULL AS sem_analitico, d.file_id, d.doc_line
        FROM f JOIN s_doc d ON d.file_id = f.file_id AND d.doc_line = f.doc_line
        LEFT JOIN a ON a.file_id = f.file_id AND a.doc_line = f.doc_line""")
    cur.execute("BEGIN TRANSACTION")
    try:
        for i, s in enumerate(sqls):
            if progress:
                progress("Montando a base de saídas do SPED Fiscal", i / len(sqls))
            cur.execute(s)
        cur.execute("COMMIT")
    except Exception:
        cur.execute("ROLLBACK")
        raise
    for t in ("s_doc", "s_child", "s_item", "s_anal", "s_item_r", "s_lin", "s_lin2"):
        cur.execute(f"DROP TABLE IF EXISTS {t}")
