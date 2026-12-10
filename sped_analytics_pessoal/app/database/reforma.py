"""Simulação da Reforma Tributária do consumo (CBS/IBS) sobre as operações já escrituradas.

Ideia: aplicar as alíquotas do ano seguinte às operações do período selecionado, como se tivessem ocorrido sob a
nova regra, e comparar com o que foi apurado hoje (PIS/Cofins do Bloco M da EFD-Contribuições e IPI do Bloco E do
SPED Fiscal). Tudo é parâmetro: alíquotas, o que sai da base de cálculo e quais CFOPs entram.

Fontes:
  * saídas: base de saídas do SPED Fiscal (fato_saidas — C100/C170/C190, C500/C590, D100/D190, D500/D590, D700/D730);
  * entradas: base consolidada SPED Fiscal + EFD-Contribuições (fato_entradas_consolidadas) — inclui serviços e
    demais créditos que só existem na EFD-Contribuições (A170, F100 etc.), agrupados como "Sem CFOP";
  * cenário atual: M200/M600 (PIS/Cofins a recolher) e E520 (IPI a recolher).

Cálculo (por linha das bases, somado por CFOP):
  base = valor contábil − ICMS − ICMS-ST − IPI − PIS − Cofins   (cada exclusão pode ser desligada)
  débito CBS  = Σ base das saídas incluídas × alíquota − Σ base das devoluções de venda (entradas) × alíquota
  crédito CBS = Σ base das entradas incluídas × alíquota − Σ base das devoluções de compra (saídas) × alíquota
  idem para o IBS. Apuração por empresa (raiz do CNPJ), mês a mês, com saldo credor levado ao mês seguinte.
"""
from __future__ import annotations

from typing import Any

import polars as pl

from app.database import bloco_e, bloco_m, saidas
from app.database.aggregates import FATO

DEFAULTS = {
    "aliq_cbs": 10.5,          # % — informado pelo usuário para o próximo ano (editável)
    "aliq_ibs": 0.1,           # % — IBS de teste (editável)
    "ipi": "zerado",           # zerado | mantido
    "excluir_icms": True, "excluir_icms_st": True, "excluir_ipi": True, "excluir_pis_cofins": True,
}

NUM = ["vl_contabil", "vl_icms", "vl_icms_st", "vl_ipi", "vl_pis", "vl_cofins"]


# --------------------------------------------------------------------------------------
# Classificação dos CFOPs (premissas padrão — cada CFOP pode ser ligado/desligado na tela)
# --------------------------------------------------------------------------------------
def classify(lado: str, cfop: str | None) -> tuple[str, str, bool]:
    """(grupo, papel, incluir por padrão). papel: normal | devolucao."""
    c = (cfop or "").strip()
    if not c.isdigit() or len(c) != 4:
        return ("Sem CFOP (EFD-Contribuições: serviços e outros créditos)", "normal", lado == "entrada")
    d, r = c[0], int(c[1:])
    if lado == "saida" and d == "7":
        return ("Exportação (sem débito)", "normal", False)
    ext = " — exterior" if d in ("3", "7") else ""
    if 151 <= r <= 159 or r in (408, 409, 552, 557, 658, 659):
        return ("Transferência entre estabelecimentos", "normal", False)
    if 201 <= r <= 212 or 410 <= r <= 413 or r == 553 or (r == 556 and lado == "saida"):
        return ("Devolução" + ext, "devolucao", True)
    if 101 <= r <= 139:
        return ("Compra/venda" + ext, "normal", True)
    if 251 <= r <= 258:
        return ("Energia elétrica", "normal", True)
    if 301 <= r <= 307:
        return ("Comunicação", "normal", True)
    if 351 <= r <= 360:
        return ("Transporte", "normal", True)
    if 401 <= r <= 407:
        return ("Compra/venda com ST" + ext, "normal", True)
    if r == 551:
        return ("Ativo imobilizado" + ext, "normal", True)
    if r == 556:
        return ("Uso e consumo" + ext, "normal", True)
    if r == 933:
        return ("Serviço sujeito ao ISS", "normal", True)
    if 601 <= r <= 699:
        return ("Créditos/ressarcimentos de ICMS", "normal", False)
    if 901 <= r <= 999:
        return ("Remessas, retornos e outras", "normal", False)
    return ("Outras operações", "normal", False)


# --------------------------------------------------------------------------------------
# Dados
# --------------------------------------------------------------------------------------
def _where(q: dict) -> tuple[str, list]:
    conds, params = ["TRUE"], []
    if q.get("filiais"):
        conds.append("cnpj_filial IN (SELECT unnest(?))")
        params.append([str(x) for x in q["filiais"]])
    if q.get("comp_ini"):
        conds.append("competencia >= ?")
        params.append(str(q["comp_ini"]))
    if q.get("comp_fim"):
        conds.append("competencia <= ?")
        params.append(str(q["comp_fim"]))
    return " AND ".join(conds), params


def _sums() -> str:
    return ", ".join(f"sum(coalesce({c}, 0))::DOUBLE AS {c}" for c in NUM)


def overview(db) -> dict:
    files = db.query("""SELECT competencia, cnpj, nome, uf FROM sys_arquivos_importados
                        WHERE ativo AND tipo_sped = 'ICMS_IPI' ORDER BY competencia, cnpj""").to_dicts()
    fil: dict[str, dict] = {}
    for f in files:
        e = fil.setdefault(f["cnpj"], {"cnpj": f["cnpj"], "nome": f["nome"], "uf": f["uf"], "competencias": []})
        e["competencias"].append(f["competencia"])
    return {"filiais": list(fil.values()), "competencias": sorted({f["competencia"] for f in files}),
            "saidas": saidas.status(db)}


def base(db, q: dict) -> pl.DataFrame:
    """Operações agrupadas por lado, competência, filial e CFOP (pequeno: meses × filiais × CFOPs)."""
    w, p = _where(q)
    df = db.query(f"""
        SELECT 'saida' AS lado, competencia, cnpj_filial, any_value(nome_filial) AS nome_filial,
               nullif(trim(cfop), '') AS cfop, count(*) AS linhas, {_sums()}
        FROM {saidas.SAIDAS} WHERE {w} GROUP BY ALL
        UNION ALL
        SELECT 'entrada', competencia, cnpj_filial, any_value(nome_filial), nullif(trim(cfop), ''), count(*), {_sums()}
        FROM {FATO} WHERE {w} GROUP BY ALL""", p + p)
    if df.height == 0:
        return df
    cls = [classify(lado, c) for lado, c in zip(df["lado"].to_list(), df["cfop"].to_list())]
    return df.with_columns(pl.Series("grupo", [c[0] for c in cls]), pl.Series("papel", [c[1] for c in cls]),
                           pl.Series("padrao", [c[2] for c in cls]),
                           pl.col("cnpj_filial").str.slice(0, 8).alias("raiz"),
                           pl.col("cfop").fill_null("").alias("cfop"))


def _params(q: dict) -> dict:
    p = {**DEFAULTS, **(q.get("params") or {})}
    p["aliq_cbs"] = float(p["aliq_cbs"] or 0)
    p["aliq_ibs"] = float(p["aliq_ibs"] or 0)
    return p


def _key(lado: str, cfop: str) -> str:
    return f"{lado}|{cfop}"


def _with_base(df: pl.DataFrame, p: dict, escolhas: dict[str, bool]) -> pl.DataFrame:
    b = pl.col("vl_contabil")
    if p["excluir_icms"]:
        b = b - pl.col("vl_icms")
    if p["excluir_icms_st"]:
        b = b - pl.col("vl_icms_st")
    if p["excluir_ipi"]:
        b = b - pl.col("vl_ipi")
    if p["excluir_pis_cofins"]:
        b = b - pl.col("vl_pis") - pl.col("vl_cofins")
    keys = [_key(lado, c) for lado, c in zip(df["lado"].to_list(), df["cfop"].to_list())]
    inc = [escolhas.get(k, d) for k, d in zip(keys, df["padrao"].to_list())]
    df = df.with_columns(b.alias("base"), pl.Series("incluir", inc, dtype=pl.Boolean))
    # efeito no débito (saídas normais − devoluções de venda) e no crédito (entradas normais − devoluções de compra)
    deb = (pl.when(pl.col("lado") == "saida").then(pl.when(pl.col("papel") == "normal").then(pl.col("base")).otherwise(0))
           .otherwise(pl.when(pl.col("papel") == "devolucao").then(-pl.col("base")).otherwise(0)))
    cred = (pl.when(pl.col("lado") == "entrada").then(pl.when(pl.col("papel") == "normal").then(pl.col("base")).otherwise(0))
            .otherwise(pl.when(pl.col("papel") == "devolucao").then(-pl.col("base")).otherwise(0)))
    return df.with_columns(pl.when(pl.col("incluir")).then(deb).otherwise(0.0).alias("base_debito"),
                           pl.when(pl.col("incluir")).then(cred).otherwise(0.0).alias("base_credito"))


def _r(v: Any) -> float:
    return round(float(v or 0), 2)


# --------------------------------------------------------------------------------------
# Cenário atual
# --------------------------------------------------------------------------------------
def atual(db, q: dict, raizes: list[str]) -> dict:
    """PIS/Cofins a recolher (M200/M600) e IPI a recolher (E520) por competência."""
    out: dict[str, Any] = {"tem_efd": False, "tem_ipi": False, "empresas_efd": []}
    emp = db.query("""SELECT DISTINCT cnpj FROM sys_arquivos_importados WHERE ativo AND tipo_sped = 'CONTRIB'
                      AND substr(cnpj, 1, 8) IN (SELECT unnest(?))""", [raizes or [""]])["cnpj"].to_list() \
        if raizes else []
    por: dict[str, dict] = {}

    def slot(c: str) -> dict:
        return por.setdefault(c, {"competencia": c, "pis_cofins_apurado": 0.0, "pis_cofins_creditos": 0.0,
                                  "pis_cofins_recolher": 0.0, "ipi_debitos": 0.0, "ipi_creditos": 0.0,
                                  "ipi_recolher": 0.0})
    if emp:
        m = bloco_m.analyze(db, {"empresas": emp, "comp_ini": q.get("comp_ini"), "comp_fim": q.get("comp_fim")})
        cons = m.get("consolidacao")
        if isinstance(cons, pl.DataFrame) and cons.height:
            out["tem_efd"] = True
            out["empresas_efd"] = emp
            for r in cons.to_dicts():
                s = slot(r["competencia"])
                s["pis_cofins_apurado"] += _r(r.get("vl_tot_cont_nc_per")) + _r(r.get("vl_tot_cont_cum_per"))
                s["pis_cofins_creditos"] += _r(r.get("vl_tot_cred_desc")) + _r(r.get("vl_tot_cred_desc_ant"))
                s["pis_cofins_recolher"] += _r(r.get("vl_tot_cont_rec"))
    ids = bloco_e.file_ids(db, q)
    if ids:
        raw = bloco_e._raw(db, ids, ["E500", "E520"])
        ipi = bloco_e._reg(raw, "E520")
        if ipi.height:
            out["tem_ipi"] = True
            for r in ipi.to_dicts():
                s = slot(r["competencia"])
                s["ipi_debitos"] += _r(r.get("vl_deb_ipi")) + _r(r.get("vl_od_ipi"))
                s["ipi_creditos"] += _r(r.get("vl_cred_ipi")) + _r(r.get("vl_oc_ipi"))
                s["ipi_recolher"] += _r(r.get("vl_sd_ipi"))
    out["por_competencia"] = [{k: (_r(v) if isinstance(v, float) else v) for k, v in s.items()}
                              for _, s in sorted(por.items())]
    return out


# --------------------------------------------------------------------------------------
# Simulação
# --------------------------------------------------------------------------------------
def simular(db, q: dict) -> dict:
    st = saidas.request(db)
    if not st.get("ready"):
        return {"pronto": False, **st}
    p = _params(q)
    escolhas = {str(k): bool(v) for k, v in (q.get("cfops") or {}).items()}
    df = base(db, q)
    if df.height == 0:
        return {"pronto": True, "vazio": True, "params": p}
    df = _with_base(df, p, escolhas)
    ac, ai = p["aliq_cbs"] / 100, p["aliq_ibs"] / 100

    # ---- mês a mês por empresa (raiz), com saldo credor transportado
    by = df.group_by(["raiz", "competencia"]).agg(
        pl.col("base_debito").sum(), pl.col("base_credito").sum(),
        pl.when(pl.col("lado") == "saida").then(pl.col("vl_contabil")).otherwise(0).sum().alias("faturamento"),
        pl.when(pl.col("lado") == "saida").then(pl.col("vl_pis") + pl.col("vl_cofins")).otherwise(0).sum()
        .alias("pc_saidas_docs"),
        pl.when(pl.col("lado") == "entrada").then(pl.col("vl_pis") + pl.col("vl_cofins")).otherwise(0).sum()
        .alias("pc_entradas_docs"),
    ).sort(["raiz", "competencia"])
    mensal: dict[str, dict] = {}
    saldo_final = {"cbs": 0.0, "ibs": 0.0}
    for raiz in by["raiz"].unique(maintain_order=True).to_list():
        sc = si = 0.0
        for r in by.filter(pl.col("raiz") == raiz).to_dicts():
            m = mensal.setdefault(r["competencia"], {
                "competencia": r["competencia"], "faturamento": 0.0, "base_debito": 0.0, "base_credito": 0.0,
                "cbs_debito": 0.0, "cbs_credito": 0.0, "cbs_saldo_anterior": 0.0, "cbs_recolher": 0.0,
                "cbs_saldo_credor": 0.0, "ibs_debito": 0.0, "ibs_credito": 0.0, "ibs_recolher": 0.0,
                "ibs_saldo_credor": 0.0, "pc_saidas_docs": 0.0, "pc_entradas_docs": 0.0})
            dc, cc = r["base_debito"] * ac, r["base_credito"] * ac
            di, ci = r["base_debito"] * ai, r["base_credito"] * ai
            m["cbs_saldo_anterior"] += sc
            nc, ni = dc - cc - sc, di - ci - si
            sc, si = max(0.0, -nc), max(0.0, -ni)
            for k, v in (("faturamento", r["faturamento"]), ("base_debito", r["base_debito"]),
                         ("base_credito", r["base_credito"]), ("cbs_debito", dc), ("cbs_credito", cc),
                         ("cbs_recolher", max(0.0, nc)), ("cbs_saldo_credor", sc), ("ibs_debito", di),
                         ("ibs_credito", ci), ("ibs_recolher", max(0.0, ni)), ("ibs_saldo_credor", si),
                         ("pc_saidas_docs", r["pc_saidas_docs"]), ("pc_entradas_docs", r["pc_entradas_docs"])):
                m[k] += v
        saldo_final["cbs"] += sc
        saldo_final["ibs"] += si

    raizes = sorted(df["raiz"].unique().to_list())
    cur = atual(db, q, raizes)
    cur_by = {r["competencia"]: r for r in cur["por_competencia"]}
    manter_ipi = p["ipi"] == "mantido"
    rows = []
    for c in sorted(mensal):
        m = {k: (_r(v) if isinstance(v, float) else v) for k, v in mensal[c].items()}
        a = cur_by.get(c, {})
        m["atual_pis_cofins"] = _r(a.get("pis_cofins_recolher"))
        m["atual_ipi"] = _r(a.get("ipi_recolher"))
        m["atual_total"] = _r(m["atual_pis_cofins"] + m["atual_ipi"])
        m["sim_ipi"] = m["atual_ipi"] if manter_ipi else 0.0
        m["sim_total"] = _r(m["cbs_recolher"] + m["ibs_recolher"] + m["sim_ipi"])
        m["variacao"] = _r(m["sim_total"] - m["atual_total"])
        rows.append(m)
    full = pl.DataFrame(rows)
    mensal_df = full.select(MENSAL_COLS)

    def tot(k: str) -> float:
        return _r(full[k].sum()) if full.height else 0.0

    n_meses = mensal_df.height
    kpis = {k: tot(k) for k in ("faturamento", "base_debito", "base_credito", "cbs_debito", "cbs_credito",
                                "cbs_recolher", "ibs_debito", "ibs_credito", "ibs_recolher", "atual_pis_cofins",
                                "atual_ipi", "atual_total", "sim_ipi", "sim_total", "variacao", "pc_saidas_docs",
                                "pc_entradas_docs")}
    kpis.update({"cbs_saldo_credor_final": _r(saldo_final["cbs"]), "ibs_saldo_credor_final": _r(saldo_final["ibs"]),
                 "meses": n_meses, "tem_efd": cur["tem_efd"], "tem_ipi": cur["tem_ipi"],
                 "carga_atual": _r(kpis["atual_total"] / kpis["faturamento"] * 100) if kpis["faturamento"] else 0.0,
                 "carga_simulada": _r(kpis["sim_total"] / kpis["faturamento"] * 100) if kpis["faturamento"] else 0.0,
                 "atual_pis_cofins_docs": _r(kpis["pc_saidas_docs"] - kpis["pc_entradas_docs"])})

    # ---- por filial (sem saldo transportado: a apuração é da empresa)
    fil = df.group_by(["cnpj_filial"]).agg(
        pl.col("nome_filial").first(), pl.col("base_debito").sum(), pl.col("base_credito").sum(),
        pl.when(pl.col("lado") == "saida").then(pl.col("vl_contabil")).otherwise(0).sum().alias("faturamento"),
    ).with_columns((pl.col("base_debito") * ac).alias("cbs_debito"), (pl.col("base_credito") * ac).alias("cbs_credito"),
                   (pl.col("base_debito") * ai).alias("ibs_debito"), (pl.col("base_credito") * ai).alias("ibs_credito"))
    fil = fil.with_columns((pl.col("cbs_debito") - pl.col("cbs_credito")).alias("cbs_liquida"),
                           (pl.col("ibs_debito") - pl.col("ibs_credito")).alias("ibs_liquido")).sort("cnpj_filial")

    # ---- por CFOP (com a escolha de inclusão)
    cf = df.group_by(["lado", "cfop", "grupo", "papel", "padrao", "incluir"]).agg(
        pl.col("linhas").sum(), pl.col(NUM).sum(), pl.col("base").sum(),
        pl.col("base_debito").sum(), pl.col("base_credito").sum())
    cf = cf.with_columns(((pl.col("base_debito") - pl.col("base_credito")) * ac).alias("efeito_cbs"),
                         pl.concat_str([pl.col("lado"), pl.lit("|"), pl.col("cfop")]).alias("chave")) \
        .sort(["lado", "cfop"], descending=[True, False])

    return {"pronto": True, "vazio": False, "params": p, "kpis": kpis, "mensal": mensal_df,
            "filiais": fil.select(FIL_COLS), "cfops": cf.select(CFOP_COLS), "atual": cur}


def ncm(db, q: dict, limit: int = 500) -> pl.DataFrame:
    """Efeito da simulação por NCM (só linhas com CFOP incluído)."""
    st = saidas.request(db)
    if not st.get("ready"):
        return pl.DataFrame()
    p = _params(q)
    escolhas = {str(k): bool(v) for k, v in (q.get("cfops") or {}).items()}
    df = base(db, q)
    if df.height == 0:
        return pl.DataFrame()
    df = _with_base(df, p, escolhas).select(["lado", "cfop", "papel", "incluir"]).unique()
    inc = df.filter(pl.col("incluir"))
    norm = [f"{lado}|{c}" for lado, c in zip(inc.filter(pl.col("papel") == "normal")["lado"].to_list(),
                                            inc.filter(pl.col("papel") == "normal")["cfop"].to_list())]
    dev = [f"{lado}|{c}" for lado, c in zip(inc.filter(pl.col("papel") == "devolucao")["lado"].to_list(),
                                           inc.filter(pl.col("papel") == "devolucao")["cfop"].to_list())]
    b = "coalesce(vl_contabil, 0)"
    for flag, cols in (("excluir_icms", ["vl_icms"]), ("excluir_icms_st", ["vl_icms_st"]), ("excluir_ipi", ["vl_ipi"]),
                       ("excluir_pis_cofins", ["vl_pis", "vl_cofins"])):
        if p[flag]:
            b += "".join(f" - coalesce({c}, 0)" for c in cols)
    w, wp = _where(q)
    ac = p["aliq_cbs"] / 100
    sql = f"""
        WITH x AS (
            SELECT 'saida' AS lado, coalesce(nullif(trim(cod_ncm), ''), '(sem NCM)') AS ncm, descr_item,
                   coalesce(nullif(trim(cfop), ''), '') AS cfop, ({b})::DOUBLE AS base, vl_contabil::DOUBLE AS vc
            FROM {saidas.SAIDAS} WHERE {w}
            UNION ALL
            SELECT 'entrada', coalesce(nullif(trim(cod_ncm), ''), '(sem NCM)'), descr_item,
                   coalesce(nullif(trim(cfop), ''), ''), ({b})::DOUBLE, vl_contabil::DOUBLE
            FROM {FATO} WHERE {w}),
        y AS (
            SELECT *, lado || '|' || cfop AS k FROM x
            WHERE lado || '|' || cfop IN (SELECT unnest(?)) OR lado || '|' || cfop IN (SELECT unnest(?)))
        SELECT ncm, CASE WHEN ncm = '(sem NCM)' THEN NULL ELSE any_value(descr_item) END AS descr_exemplo,
               sum(CASE WHEN lado = 'saida' AND k IN (SELECT unnest(?)) THEN vc ELSE 0 END) AS vendas,
               sum(CASE WHEN lado = 'saida' AND k IN (SELECT unnest(?)) THEN base
                        WHEN lado = 'entrada' AND k IN (SELECT unnest(?)) THEN -base ELSE 0 END) AS base_debito,
               sum(CASE WHEN lado = 'entrada' AND k IN (SELECT unnest(?)) THEN vc ELSE 0 END) AS compras,
               sum(CASE WHEN lado = 'entrada' AND k IN (SELECT unnest(?)) THEN base
                        WHEN lado = 'saida' AND k IN (SELECT unnest(?)) THEN -base ELSE 0 END) AS base_credito
        FROM y GROUP BY ncm"""
    norm_l, dev_l = norm or [""], dev or [""]
    out = db.query(sql, wp + wp + [norm_l, dev_l, norm_l, norm_l, dev_l, norm_l, norm_l, dev_l])
    if out.height == 0:
        return out
    out = out.with_columns((pl.col("base_debito") * ac).alias("cbs_debito"),
                           (pl.col("base_credito") * ac).alias("cbs_credito"))
    out = out.with_columns((pl.col("cbs_debito") - pl.col("cbs_credito")).alias("cbs_liquida"))
    return out.sort(pl.col("cbs_liquida").abs(), descending=True).head(limit).select(NCM_COLS)


# --------------------------------------------------------------------------------------
# Rótulos e exportação
# --------------------------------------------------------------------------------------
MENSAL_COLS = ["competencia", "faturamento", "base_debito", "base_credito", "cbs_debito", "cbs_credito",
               "cbs_saldo_anterior", "cbs_recolher", "cbs_saldo_credor", "ibs_debito", "ibs_credito", "ibs_recolher",
               "sim_ipi", "sim_total", "atual_pis_cofins", "atual_ipi", "atual_total", "variacao"]
FIL_COLS = ["cnpj_filial", "nome_filial", "faturamento", "base_debito", "base_credito", "cbs_debito", "cbs_credito",
            "cbs_liquida", "ibs_debito", "ibs_credito", "ibs_liquido"]
CFOP_COLS = ["chave", "lado", "cfop", "grupo", "papel", "padrao", "incluir", "linhas", "vl_contabil", "vl_icms",
             "vl_icms_st", "vl_ipi", "vl_pis", "vl_cofins", "base", "base_debito", "base_credito", "efeito_cbs"]
NCM_COLS = ["ncm", "descr_exemplo", "vendas", "base_debito", "cbs_debito", "compras", "base_credito", "cbs_credito",
            "cbs_liquida"]

LABELS = {
    "competencia": "Competência", "faturamento": "Saídas (valor contábil)", "base_debito": "Base do débito",
    "base_credito": "Base do crédito", "cbs_debito": "CBS débito", "cbs_credito": "CBS crédito",
    "cbs_saldo_anterior": "Saldo credor CBS anterior", "cbs_recolher": "CBS a recolher",
    "cbs_saldo_credor": "Saldo credor CBS a transportar", "ibs_debito": "IBS débito", "ibs_credito": "IBS crédito",
    "ibs_recolher": "IBS a recolher", "sim_ipi": "IPI simulado", "sim_total": "Total simulado",
    "atual_pis_cofins": "PIS/Cofins a recolher hoje (Bloco M)", "atual_ipi": "IPI a recolher hoje (E520)",
    "atual_total": "Total hoje", "variacao": "Variação (simulado − hoje)", "cnpj_filial": "CNPJ filial",
    "nome_filial": "Filial", "cbs_liquida": "CBS líquida (débito − crédito)", "ibs_liquido": "IBS líquido",
    "chave": "Chave", "lado": "Lado", "cfop": "CFOP", "grupo": "Grupo", "papel": "Papel", "padrao": "Incluído por padrão",
    "incluir": "Incluído", "linhas": "Linhas", "vl_contabil": "Valor contábil", "vl_icms": "ICMS",
    "vl_icms_st": "ICMS-ST", "vl_ipi": "IPI", "vl_pis": "PIS", "vl_cofins": "Cofins", "base": "Base de cálculo",
    "efeito_cbs": "Efeito na CBS (+ débito / − crédito)", "ncm": "NCM", "descr_exemplo": "Descrição (exemplo)",
    "vendas": "Vendas (valor contábil)", "compras": "Compras (valor contábil)",
}


def describe(q: dict, p: dict) -> dict[str, str]:
    out = {
        "Objetivo": "Simulação: operações do período selecionado tributadas pelas alíquotas informadas da CBS/IBS",
        "Alíquota CBS": f"{p['aliq_cbs']:.2f}%", "Alíquota IBS": f"{p['aliq_ibs']:.2f}%",
        "IPI": "zerado na simulação" if p["ipi"] != "mantido" else "mantido como apurado hoje (E520)",
        "Base de cálculo": "valor contábil" + "".join(
            f" − {n}" for f, n in (("excluir_icms", "ICMS"), ("excluir_icms_st", "ICMS-ST"), ("excluir_ipi", "IPI"),
                                   ("excluir_pis_cofins", "PIS/Cofins")) if p[f]),
        "Apuração": "por empresa (raiz do CNPJ), mês a mês, saldo credor transportado para o mês seguinte",
        "Cenário atual": "PIS/Cofins a recolher do M200/M600 (EFD-Contribuições) e IPI a recolher do E520",
        "Limitações": ("premissas ajustáveis, não substituem a legislação; não considera regimes específicos, "
                       "reduções de alíquota, crédito presumido, fornecedores do Simples Nacional, split payment "
                       "nem efeito da reforma sobre preços; serviços prestados só entram se escriturados no SPED "
                       "Fiscal"),
    }
    if q.get("filiais"):
        out["Filiais (CNPJ)"] = ", ".join(q["filiais"])
    if q.get("comp_ini") or q.get("comp_fim"):
        out["Período"] = f"{q.get('comp_ini') or 'início'} a {q.get('comp_fim') or 'fim'}"
    return out
