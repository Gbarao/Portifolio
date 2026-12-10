"""Análise do Bloco E do SPED Fiscal (EFD ICMS/IPI): apuração do ICMS próprio, do ICMS-ST, do DIFAL/FCP e do IPI.

Fonte: as linhas originais guardadas na importação (sf_linhas) — os valores são os informados pelo contribuinte, registro
a registro. Sobre eles a tela oferece:
  * demonstrativo da apuração do ICMS (E110) por competência e filial: débitos, créditos, saldo credor anterior,
    deduções, ICMS a recolher e saldo credor a transportar;
  * ICMS-ST por UF (E200/E210), DIFAL/FCP por UF (E300/E310), IPI (E500/E510/E520/E530);
  * ajustes (E111/E220/E311), obrigações a recolher (E116/E250/E316) e valores declaratórios (E115);
  * conferência dos débitos e créditos do E110 com os registros analíticos dos documentos (C190, C590, D190, D590,
    D730) e do IPI do E520 com o E510;
  * resumo por CFOP dos analíticos (inclui as entradas sem crédito de ICMS, para revisão);
  * verificações aritméticas entre os registros.
"""
from __future__ import annotations

from typing import Any

import polars as pl

from app.parser import catalog

TIPO = "ICMS_IPI"
E_REGS = ["E100", "E110", "E111", "E115", "E116", "E200", "E210", "E220", "E250", "E300", "E310", "E311", "E316",
          "E500", "E510", "E520", "E530"]
ANAL_REGS = ("C190", "C590", "D190", "D590", "D730")
TOL = 0.011

# 4º caractere do código de ajuste da apuração (Tabela 5.1.1): utilização do ajuste
NATUREZA_AJUSTE = {"0": "Outros débitos", "1": "Estorno de créditos", "2": "Outros créditos",
                   "3": "Estorno de débitos", "4": "Deduções do imposto apurado", "5": "Débitos especiais"}


# --------------------------------------------------------------------------------------
# Leitura
# --------------------------------------------------------------------------------------
def file_ids(db, q: dict) -> list[int]:
    conds, params = ["ativo", "tipo_sped = ?"], [TIPO]
    if q.get("filiais"):
        conds.append("cnpj IN (SELECT unnest(?))")
        params.append([str(x) for x in q["filiais"]])
    if q.get("comp_ini"):
        conds.append("competencia >= ?")
        params.append(str(q["comp_ini"]))
    if q.get("comp_fim"):
        conds.append("competencia <= ?")
        params.append(str(q["comp_fim"]))
    df = db.query(f"SELECT id_arquivo FROM sys_arquivos_importados WHERE {' AND '.join(conds)}", params)
    return [int(x) for x in df["id_arquivo"].to_list()] if df.height else []


def overview(db) -> dict:
    files = db.query("""
        SELECT a.id_arquivo, a.competencia, a.cnpj, a.nome, a.uf, a.finalidade,
               EXISTS (SELECT 1 FROM linhas_contagem c WHERE c.file_id = a.id_arquivo) AS indexado,
               coalesce((SELECT sum(n) FROM linhas_contagem c WHERE c.file_id = a.id_arquivo AND c.reg LIKE 'E%'
                         AND c.reg NOT IN ('E001', 'E990')), 0) AS linhas_e
        FROM sys_arquivos_importados a WHERE a.ativo AND a.tipo_sped = ?
        ORDER BY a.competencia, a.cnpj""", [TIPO]).to_dicts()
    fil: dict[str, dict] = {}
    for f in files:
        e = fil.setdefault(f["cnpj"], {"cnpj": f["cnpj"], "nome": f["nome"], "uf": f["uf"], "competencias": []})
        e["competencias"].append(f["competencia"])
        e["nome"] = f["nome"] or e["nome"]
    return {"arquivos": files, "filiais": list(fil.values()),
            "competencias": sorted({f["competencia"] for f in files}),
            "pendentes": sum(1 for f in files if not f["indexado"]),
            "sem_bloco_e": sum(1 for f in files if f["indexado"] and not f["linhas_e"])}


def _raw(db, ids: list[int], regs: list[str] | None = None) -> pl.DataFrame:
    if not ids:
        return pl.DataFrame()
    df = db.query(f"""
        SELECT l.file_id, l.line_no, l.reg, l.linha, a.competencia, a.cnpj AS cnpj_filial, a.nome AS nome_filial,
               a.uf AS uf_filial
        FROM sf_linhas l JOIN sys_arquivos_importados a ON a.id_arquivo = l.file_id
        WHERE l.file_id IN ({','.join(map(str, ids))}) AND l.reg IN (SELECT unnest(?))""", [regs or E_REGS])
    if df.height == 0:
        return df
    return df.with_columns(pl.col("linha").str.split("|").alias("f")).with_columns(
        (pl.col("f").list.len() - 3).alias("nf"))


def _cast(expr: pl.Expr, kind: str) -> pl.Expr:
    e = pl.when(expr == "").then(None).otherwise(expr)
    if kind in ("money", "qty"):
        return e.str.replace(",", ".", literal=True).cast(pl.Float64, strict=False)
    if kind == "date":
        return e.str.strptime(pl.Date, "%d%m%Y", strict=False)
    return e


BASE_COLS = ["file_id", "line_no", "competencia", "cnpj_filial", "nome_filial", "uf_filial"]


def _reg(raw: pl.DataFrame, reg: str) -> pl.DataFrame:
    """Linhas de um registro com os campos do leiaute (nomes em minúsculas)."""
    lay = catalog.LAYOUTS[TIPO][reg]
    kinds = {"money": pl.Float64, "qty": pl.Float64, "date": pl.Date}
    if raw.height == 0 or raw.filter(pl.col("reg") == reg).height == 0:
        return pl.DataFrame(schema={
            "file_id": pl.Int64, "line_no": pl.Int64, "competencia": pl.Utf8, "cnpj_filial": pl.Utf8,
            "nome_filial": pl.Utf8, "uf_filial": pl.Utf8,
            **{f.lower(): kinds.get(catalog.field_kind(f), pl.Utf8) for f in lay[1:]}})
    sub = raw.filter(pl.col("reg") == reg)
    exprs = [_cast(pl.col("f").list.get(k + 1, null_on_oob=True), catalog.field_kind(f)).alias(f.lower())
             for k, f in enumerate(lay[1:], start=1)]
    return sub.select([pl.col(c) for c in BASE_COLS] + exprs).sort(["file_id", "line_no"])


def _asof(child: pl.DataFrame, parent: pl.DataFrame, cols: dict[str, str]) -> pl.DataFrame:
    """Liga cada linha filha à linha-pai imediatamente anterior no mesmo arquivo."""
    if child.height == 0 or parent.height == 0:
        return child.with_columns([pl.lit(None, parent.schema.get(k, pl.Utf8)).alias(v) for k, v in cols.items()])
    p = parent.select(["file_id", pl.col("line_no").alias("parent_line")] +
                      [pl.col(k).alias(v) for k, v in cols.items()]).sort("parent_line")
    return child.sort("line_no").join_asof(p, left_on="line_no", right_on="parent_line", by="file_id",
                                           strategy="backward", check_sortedness=False).drop("parent_line")


def _r(v: Any) -> float:
    return round(float(v or 0), 2)


def _sum(df: pl.DataFrame, col: str) -> float:
    return _r(df[col].fill_null(0).sum()) if df.height and col in df.columns else 0.0


def _num(expr: str) -> str:
    return f"coalesce(TRY_CAST(replace(nullif({expr}, ''), ',', '.') AS DECIMAL(18,2)), 0)"


def _pos(reg: str, field: str) -> int | None:
    lay = catalog.LAYOUTS[TIPO].get(reg) or []
    return lay.index(field) + 2 if field in lay else None


def _pick(field: str) -> str:
    whens = [f"WHEN '{r}' THEN f[{_pos(r, field)}]" for r in ANAL_REGS if _pos(r, field)]
    return f"CASE reg {' '.join(whens)} END" if whens else "NULL"


def analiticos(db, ids: list[int]) -> pl.DataFrame:
    """Registros analíticos dos documentos (C190, C590, D190, D590, D730) somados por arquivo, CFOP, CST e alíquota."""
    if not ids:
        return pl.DataFrame()
    return db.query(f"""
        WITH b AS (
            SELECT file_id, reg, string_split(linha, '|') AS f FROM sf_linhas
            WHERE file_id IN ({','.join(map(str, ids))}) AND reg IN (SELECT unnest(?)))
        SELECT a.competencia, a.cnpj AS cnpj_filial, a.nome AS nome_filial, b.file_id,
               {_pick('CFOP')} AS cfop, {_pick('CST_ICMS')} AS cst_icms,
               {_num(_pick('ALIQ_ICMS'))} AS aliq_icms,
               count(*) AS registros,
               sum({_num(_pick('VL_OPR'))}) AS vl_opr, sum({_num(_pick('VL_BC_ICMS'))}) AS vl_bc_icms,
               sum({_num(_pick('VL_ICMS'))}) AS vl_icms, sum({_num(_pick('VL_ICMS_ST'))}) AS vl_icms_st,
               sum({_num(_pick('VL_IPI'))}) AS vl_ipi
        FROM b JOIN sys_arquivos_importados a ON a.id_arquivo = b.file_id
        GROUP BY ALL""", [list(ANAL_REGS)])


def _cfop_lado(cfop: pl.Expr) -> pl.Expr:
    """Lado da apuração do ICMS: 1605 é débito (estorno de crédito) e 5605 é crédito (estorno de débito)."""
    d = cfop.str.slice(0, 1)
    return (pl.when(cfop == "1605").then(pl.lit("Débito"))
            .when(cfop == "5605").then(pl.lit("Crédito"))
            .when(d.is_in(["5", "6", "7"])).then(pl.lit("Débito"))
            .when(d.is_in(["1", "2", "3"])).then(pl.lit("Crédito"))
            .otherwise(pl.lit("")))


# --------------------------------------------------------------------------------------
# Análise
# --------------------------------------------------------------------------------------
def analyze(db, q: dict) -> dict[str, Any]:
    ids = file_ids(db, q)
    raw = _raw(db, ids)
    out: dict[str, Any] = {"ids": ids}

    # ---- ICMS próprio
    e100 = _reg(raw, "E100")
    e110 = _asof(_reg(raw, "E110"), e100, {"dt_ini": "dt_ini", "dt_fin": "dt_fin"})
    e110 = e110.with_columns(
        (pl.col("vl_tot_debitos").fill_null(0) + pl.col("vl_aj_debitos").fill_null(0)
         + pl.col("vl_tot_aj_debitos").fill_null(0) + pl.col("vl_estornos_cred").fill_null(0)).alias("total_debitos"),
        (pl.col("vl_tot_creditos").fill_null(0) + pl.col("vl_aj_creditos").fill_null(0)
         + pl.col("vl_tot_aj_creditos").fill_null(0) + pl.col("vl_estornos_deb").fill_null(0)).alias("total_creditos"))
    out["apuracao"] = e110

    # ---- ajustes (E111 / E220 / E311)
    e200 = _reg(raw, "E200")
    e300 = _reg(raw, "E300")
    aj = []
    for reg, ap, parent in (("E111", "ICMS próprio", None), ("E220", "ICMS-ST", e200), ("E311", "DIFAL/FCP", e300)):
        d = _reg(raw, reg)
        d = _asof(d, parent, {"uf": "uf"}) if parent is not None else d.with_columns(pl.col("uf_filial").alias("uf"))
        aj.append(d.with_columns(pl.lit(reg).alias("reg"), pl.lit(ap).alias("apuracao")))
    ajustes = pl.concat(aj, how="diagonal_relaxed")
    ajustes = ajustes.with_columns(
        pl.col("cod_aj_apur").str.slice(3, 1).replace_strict(NATUREZA_AJUSTE, default="").alias("natureza"))
    out["ajustes"] = ajustes

    # ---- obrigações (E116 / E250 / E316)
    ob = []
    for reg, ap, parent in (("E116", "ICMS próprio", None), ("E250", "ICMS-ST", e200), ("E316", "DIFAL/FCP", e300)):
        d = _reg(raw, reg)
        d = _asof(d, parent, {"uf": "uf"}) if parent is not None else d.with_columns(pl.col("uf_filial").alias("uf"))
        ob.append(d.with_columns(pl.lit(reg).alias("reg"), pl.lit(ap).alias("apuracao")))
    out["obrigacoes"] = pl.concat(ob, how="diagonal_relaxed")
    out["declaratorios"] = _reg(raw, "E115")

    # ---- ST e DIFAL/FCP por UF
    out["st"] = _asof(_reg(raw, "E210"), e200, {"uf": "uf", "dt_ini": "dt_ini", "dt_fin": "dt_fin"})
    out["difal"] = _asof(_reg(raw, "E310"), e300, {"uf": "uf", "dt_ini": "dt_ini", "dt_fin": "dt_fin"})

    # ---- IPI
    e500 = _reg(raw, "E500")
    per = {"ind_apur": "ind_apur", "dt_ini": "dt_ini", "dt_fin": "dt_fin"}
    out["ipi"] = _asof(_reg(raw, "E520"), e500, per)
    out["ipi_cfop"] = _asof(_reg(raw, "E510"), e500, per)
    out["ipi_ajustes"] = _asof(_reg(raw, "E530"), e500, per)

    # ---- analíticos dos documentos
    an = analiticos(db, ids)
    if an.height:
        an = an.with_columns(
            pl.col("vl_opr", "vl_bc_icms", "vl_icms", "vl_icms_st", "vl_ipi", "aliq_icms").cast(pl.Float64),
            _cfop_lado(pl.col("cfop")).alias("lado"),
            pl.when(pl.col("cfop").str.slice(0, 1).is_in(["1", "2", "3"])).then(pl.lit("Entrada"))
            .when(pl.col("cfop").str.slice(0, 1).is_in(["5", "6", "7"])).then(pl.lit("Saída"))
            .otherwise(pl.lit("")).alias("tipo"))
    out["cfop"] = an.drop("file_id").group_by(
        ["competencia", "cnpj_filial", "nome_filial", "tipo", "lado", "cfop", "cst_icms", "aliq_icms"]).agg(
        pl.col("registros").sum(), pl.col("vl_opr", "vl_bc_icms", "vl_icms", "vl_icms_st", "vl_ipi").sum()
    ).sort(["competencia", "cnpj_filial", "cfop", "cst_icms"]) if an.height else pl.DataFrame()

    out["conferencia"] = _conferencia(e110, an, out["ipi"], out["ipi_cfop"])
    out["verificacoes"] = _checks(e110, ajustes, out["obrigacoes"], out["st"], out["difal"], out["ipi"])
    out["leiaute"] = _layout_warnings(raw)
    out["kpis"] = _kpis(e110, out["st"], out["difal"], out["ipi"], an)
    return out


def _conferencia(e110: pl.DataFrame, an: pl.DataFrame, ipi: pl.DataFrame, ipi_cfop: pl.DataFrame) -> pl.DataFrame:
    rows: list[dict] = []
    docs: dict[tuple[int, str], float] = {}
    if an.height:
        for r in an.group_by(["file_id", "lado"]).agg(pl.col("vl_icms").sum()).to_dicts():
            docs[(r["file_id"], r["lado"])] = _r(r["vl_icms"])
    for r in e110.to_dicts():
        for lado, campo, nome in (("Débito", "vl_tot_debitos", "Débitos (VL_TOT_DEBITOS)"),
                                  ("Crédito", "vl_tot_creditos", "Créditos (VL_TOT_CREDITOS)")):
            d = docs.get((r["file_id"], lado), 0.0)
            rows.append({"competencia": r["competencia"], "cnpj_filial": r["cnpj_filial"],
                         "nome_filial": r["nome_filial"], "apuracao": "ICMS próprio (E110)", "item": nome,
                         "valor_apuracao": _r(r[campo]), "valor_documentos": d, "diferenca": _r(_r(r[campo]) - d),
                         "file_id": r["file_id"], "line_no": r["line_no"]})
    if ipi.height:
        c = ipi_cfop.with_columns(pl.col("cfop").str.slice(0, 1).alias("d"))
        for r in ipi.to_dicts():
            sub = c.filter((pl.col("file_id") == r["file_id"]) & (pl.col("dt_ini") == r["dt_ini"])) \
                if c.height else c
            for digs, campo, nome in ((["5", "6", "7"], "vl_deb_ipi", "Débitos do IPI (VL_DEB_IPI)"),
                                      (["1", "2", "3"], "vl_cred_ipi", "Créditos do IPI (VL_CRED_IPI)")):
                d = _sum(sub.filter(pl.col("d").is_in(digs)), "vl_ipi") if sub.height else 0.0
                rows.append({"competencia": r["competencia"], "cnpj_filial": r["cnpj_filial"],
                             "nome_filial": r["nome_filial"], "apuracao": "IPI (E520 x E510)", "item": nome,
                             "valor_apuracao": _r(r[campo]), "valor_documentos": d,
                             "diferenca": _r(_r(r[campo]) - d), "file_id": r["file_id"], "line_no": r["line_no"]})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


def _checks(e110, ajustes, obrig, st, difal, ipi) -> pl.DataFrame:
    rows: list[dict] = []

    def add(r: dict, ap: str, desc: str, esperado: float, informado: float, reg: str, uf: str | None = None) -> None:
        dif = _r(informado - esperado)
        rows.append({"competencia": r["competencia"], "cnpj_filial": r["cnpj_filial"], "nome_filial": r["nome_filial"],
                     "apuracao": ap, "uf": uf or r.get("uf_filial"), "registro": reg, "verificacao": desc,
                     "esperado": _r(esperado), "informado": _r(informado), "diferenca": dif,
                     "status": "OK" if abs(dif) < TOL else "DIVERGENTE", "file_id": r["file_id"],
                     "line_no": r["line_no"]})

    v = lambda r, k: _r(r.get(k))  # noqa: E731
    # ICMS próprio
    prev: dict[str, dict] = {}
    for r in e110.sort(["cnpj_filial", "competencia"]).to_dicts():
        deb = v(r, "vl_tot_debitos") + v(r, "vl_aj_debitos") + v(r, "vl_tot_aj_debitos") + v(r, "vl_estornos_cred")
        cred = (v(r, "vl_tot_creditos") + v(r, "vl_aj_creditos") + v(r, "vl_tot_aj_creditos")
                + v(r, "vl_estornos_deb") + v(r, "vl_sld_credor_ant"))
        ap = "ICMS próprio"
        add(r, ap, "Saldo devedor apurado = débitos − créditos (inclui saldo credor anterior), quando positivo",
            max(0.0, deb - cred), v(r, "vl_sld_apurado"), "E110")
        add(r, ap, "ICMS a recolher = saldo devedor apurado − deduções", v(r, "vl_sld_apurado") - v(r, "vl_tot_ded"),
            v(r, "vl_icms_recolher"), "E110")
        add(r, ap, "Saldo credor a transportar = créditos − débitos, quando positivo", max(0.0, cred - deb),
            v(r, "vl_sld_credor_transportar"), "E110")
        a = ajustes.filter((pl.col("file_id") == r["file_id"]) & (pl.col("reg") == "E111")
                           & (pl.col("cod_aj_apur").str.slice(2, 1) == "0")) if ajustes.height else ajustes
        for nat, campo, nome in (("0", "vl_tot_aj_debitos", "Outros débitos (VL_TOT_AJ_DEBITOS)"),
                                 ("1", "vl_estornos_cred", "Estornos de créditos (VL_ESTORNOS_CRED)"),
                                 ("2", "vl_tot_aj_creditos", "Outros créditos (VL_TOT_AJ_CREDITOS)"),
                                 ("3", "vl_estornos_deb", "Estornos de débitos (VL_ESTORNOS_DEB)")):
            soma = _sum(a.filter(pl.col("cod_aj_apur").str.slice(3, 1) == nat), "vl_aj_apur") if a.height else 0.0
            if soma or v(r, campo):
                add(r, ap, f"{nome} = soma dos E111 com código de utilização {nat}", soma, v(r, campo), "E110/E111")
        o = obrig.filter((pl.col("file_id") == r["file_id"]) & (pl.col("reg") == "E116")) if obrig.height else obrig
        if o.height or v(r, "vl_icms_recolher") or v(r, "deb_esp"):
            add(r, ap, "Obrigações a recolher (soma dos E116) = ICMS a recolher + débitos especiais",
                v(r, "vl_icms_recolher") + v(r, "deb_esp"), _sum(o, "vl_or"), "E116")
        p = prev.get(r["cnpj_filial"])
        if p is not None and _next_comp(p["competencia"]) == r["competencia"]:
            add(r, ap, f"Saldo credor anterior = saldo credor transportado em {p['competencia']}",
                v(p, "vl_sld_credor_transportar"), v(r, "vl_sld_credor_ant"), "E110")
        prev[r["cnpj_filial"]] = r

    # ICMS-ST
    for r in st.to_dicts():
        deb = v(r, "vl_retencao_st") + v(r, "vl_out_deb_st") + v(r, "vl_aj_debitos_st")
        cred = (v(r, "vl_sld_cred_ant_st") + v(r, "vl_devol_st") + v(r, "vl_ressarc_st") + v(r, "vl_out_cred_st")
                + v(r, "vl_aj_creditos_st"))
        add(r, "ICMS-ST", "Saldo devedor = débitos − créditos, quando positivo", max(0.0, deb - cred),
            v(r, "vl_sld_dev_ant_st"), "E210", r.get("uf"))
        add(r, "ICMS-ST", "ICMS-ST a recolher = saldo devedor − deduções",
            v(r, "vl_sld_dev_ant_st") - v(r, "vl_deducoes_st"), v(r, "vl_icms_recol_st"), "E210", r.get("uf"))
        add(r, "ICMS-ST", "Saldo credor a transportar = créditos − débitos, quando positivo", max(0.0, cred - deb),
            v(r, "vl_sld_cred_st_transportar"), "E210", r.get("uf"))
        o = obrig.filter((pl.col("file_id") == r["file_id"]) & (pl.col("reg") == "E250")
                         & (pl.col("uf") == r.get("uf"))) if obrig.height else obrig
        if o.height or v(r, "vl_icms_recol_st") or v(r, "deb_esp_st"):
            add(r, "ICMS-ST", "Obrigações (soma dos E250) = ICMS-ST a recolher + débitos especiais",
                v(r, "vl_icms_recol_st") + v(r, "deb_esp_st"), _sum(o, "vl_or"), "E250", r.get("uf"))

    # DIFAL / FCP
    for r in difal.to_dicts():
        deb = v(r, "vl_tot_debitos_difal") + v(r, "vl_out_deb_difal")
        cred = v(r, "vl_sld_cred_ant_difal") + v(r, "vl_tot_creditos_difal") + v(r, "vl_out_cred_difal")
        add(r, "DIFAL", "Saldo devedor do DIFAL = débitos − créditos, quando positivo", max(0.0, deb - cred),
            v(r, "vl_sld_dev_ant_difal"), "E310", r.get("uf"))
        add(r, "DIFAL", "DIFAL a recolher = saldo devedor − deduções",
            v(r, "vl_sld_dev_ant_difal") - v(r, "vl_deducoes_difal"), v(r, "vl_recol_difal"), "E310", r.get("uf"))
        deb = v(r, "vl_tot_deb_fcp") + v(r, "vl_out_deb_fcp")
        cred = v(r, "vl_sld_cred_ant_fcp") + v(r, "vl_tot_cred_fcp") + v(r, "vl_out_cred_fcp")
        add(r, "FCP", "Saldo devedor do FCP = débitos − créditos, quando positivo", max(0.0, deb - cred),
            v(r, "vl_sld_dev_ant_fcp"), "E310", r.get("uf"))
        add(r, "FCP", "FCP a recolher = saldo devedor − deduções",
            v(r, "vl_sld_dev_ant_fcp") - v(r, "vl_deducoes_fcp"), v(r, "vl_recol_fcp"), "E310", r.get("uf"))

    # IPI
    for r in ipi.to_dicts():
        saldo = (v(r, "vl_deb_ipi") + v(r, "vl_od_ipi")) - (v(r, "vl_sd_ant_ipi") + v(r, "vl_cred_ipi")
                                                            + v(r, "vl_oc_ipi"))
        add(r, "IPI", "Saldo devedor = débitos + outros débitos − (saldo anterior + créditos + outros créditos)",
            max(0.0, saldo), v(r, "vl_sd_ipi"), "E520")
        add(r, "IPI", "Saldo credor = créditos − débitos, quando positivo", max(0.0, -saldo), v(r, "vl_sc_ipi"), "E520")
    return pl.DataFrame(rows) if rows else pl.DataFrame()


def _next_comp(c: str) -> str:
    y, m = int(c[:4]), int(c[5:7])
    return f"{y + (m == 12)}-{1 if m == 12 else m + 1:02d}"


def _last_by_filial(df: pl.DataFrame, col: str, keys: list[str] | None = None) -> float:
    """Soma do valor do último período de cada filial (saldos credores são estoque, não fluxo)."""
    if df.height == 0:
        return 0.0
    k = ["cnpj_filial"] + (keys or [])
    last = df.sort(["competencia", "line_no"]).group_by(k).agg(pl.col(col).last())
    return _sum(last, col)


def _first_by_filial(df: pl.DataFrame, col: str) -> float:
    if df.height == 0:
        return 0.0
    return _sum(df.sort(["competencia", "line_no"]).group_by("cnpj_filial").agg(pl.col(col).first()), col)


def _kpis(e110, st, difal, ipi, an) -> dict:
    k: dict[str, float] = {
        "debitos": _sum(e110, "total_debitos"), "creditos": _sum(e110, "total_creditos"),
        "debitos_documentos": _sum(e110, "vl_tot_debitos"), "creditos_documentos": _sum(e110, "vl_tot_creditos"),
        "sld_credor_inicial": _first_by_filial(e110, "vl_sld_credor_ant"),
        "deducoes": _sum(e110, "vl_tot_ded"), "icms_recolher": _sum(e110, "vl_icms_recolher"),
        "deb_esp": _sum(e110, "deb_esp"),
        "sld_credor_final": _last_by_filial(e110, "vl_sld_credor_transportar"),
        "st_recolher": _sum(st, "vl_icms_recol_st"), "st_deb_esp": _sum(st, "deb_esp_st"),
        "st_sld_credor_final": _last_by_filial(st, "vl_sld_cred_st_transportar", ["uf"]),
        "difal_recolher": _sum(difal, "vl_recol_difal"), "fcp_recolher": _sum(difal, "vl_recol_fcp"),
        "difal_deb_esp": _sum(difal, "deb_esp_difal") + _sum(difal, "deb_esp_fcp"),
        "difal_sld_credor_final": _last_by_filial(difal, "vl_sld_cred_transportar_difal", ["uf"])
        + _last_by_filial(difal, "vl_sld_cred_transportar_fcp", ["uf"]),
        "ipi_debitos": _sum(ipi, "vl_deb_ipi") + _sum(ipi, "vl_od_ipi"),
        "ipi_creditos": _sum(ipi, "vl_cred_ipi") + _sum(ipi, "vl_oc_ipi"),
        "ipi_recolher": _sum(ipi, "vl_sd_ipi"),
        "ipi_sld_credor_final": _last_by_filial(ipi, "vl_sc_ipi"),
    }
    k["total_pagar"] = _r(k["icms_recolher"] + k["deb_esp"] + k["st_recolher"] + k["st_deb_esp"] + k["difal_recolher"]
                          + k["fcp_recolher"] + k["difal_deb_esp"] + k["ipi_recolher"])
    k["total_credor"] = _r(k["sld_credor_final"] + k["st_sld_credor_final"] + k["difal_sld_credor_final"]
                           + k["ipi_sld_credor_final"])
    if an.height:
        ent = an.filter(pl.col("tipo") == "Entrada")
        sem = ent.filter((pl.col("vl_icms").abs() < 0.005) & (pl.col("vl_opr") > 0))
        k["entradas_valor"] = _sum(ent, "vl_opr")
        k["entradas_sem_credito_valor"] = _sum(sem, "vl_opr")
        k["entradas_sem_credito_cfops"] = int(sem["cfop"].n_unique())
    else:
        k["entradas_valor"] = k["entradas_sem_credito_valor"] = 0.0
        k["entradas_sem_credito_cfops"] = 0
    return k


def _layout_warnings(raw: pl.DataFrame) -> list[dict]:
    if raw.height == 0:
        return []
    out = []
    counts = raw.group_by(["reg", "nf"]).agg(pl.len().alias("n"))
    for reg in counts["reg"].unique().to_list():
        lay = catalog.LAYOUTS[TIPO].get(reg)
        if not lay:
            continue
        sub = counts.filter((pl.col("reg") == reg) & (pl.col("nf") != len(lay) - 1))
        if sub.height:
            out.append({"reg": reg, "linhas": int(sub["n"].sum()), "campos_encontrados": sorted(sub["nf"].to_list()),
                        "campos_esperados": [len(lay) - 1]})
    return out


# --------------------------------------------------------------------------------------
# Seções (tela e Excel)
# --------------------------------------------------------------------------------------
_ID = ["competencia", "cnpj_filial", "nome_filial"]
SECTIONS = {   # chave -> (aba do Excel, colunas)
    "apuracao": ("ICMS próprio (E110)", _ID + ["uf_filial", "dt_ini", "dt_fin", "vl_tot_debitos", "vl_aj_debitos",
                 "vl_tot_aj_debitos", "vl_estornos_cred", "total_debitos", "vl_tot_creditos", "vl_aj_creditos",
                 "vl_tot_aj_creditos", "vl_estornos_deb", "total_creditos", "vl_sld_credor_ant", "vl_sld_apurado",
                 "vl_tot_ded", "vl_icms_recolher", "vl_sld_credor_transportar", "deb_esp", "file_id", "line_no"]),
    "st": ("ICMS-ST (E210)", _ID + ["uf", "dt_ini", "dt_fin", "ind_mov_st", "vl_sld_cred_ant_st", "vl_devol_st",
           "vl_ressarc_st", "vl_out_cred_st", "vl_aj_creditos_st", "vl_retencao_st", "vl_out_deb_st",
           "vl_aj_debitos_st", "vl_sld_dev_ant_st", "vl_deducoes_st", "vl_icms_recol_st",
           "vl_sld_cred_st_transportar", "deb_esp_st", "file_id", "line_no"]),
    "difal": ("DIFAL-FCP (E310)", _ID + ["uf", "dt_ini", "dt_fin", "ind_mov_fcp_difal", "vl_sld_cred_ant_difal",
              "vl_tot_debitos_difal", "vl_out_deb_difal", "vl_tot_creditos_difal", "vl_out_cred_difal",
              "vl_sld_dev_ant_difal", "vl_deducoes_difal", "vl_recol_difal", "vl_sld_cred_transportar_difal",
              "deb_esp_difal", "vl_sld_cred_ant_fcp", "vl_tot_deb_fcp", "vl_out_deb_fcp", "vl_tot_cred_fcp",
              "vl_out_cred_fcp", "vl_sld_dev_ant_fcp", "vl_deducoes_fcp", "vl_recol_fcp",
              "vl_sld_cred_transportar_fcp", "deb_esp_fcp", "file_id", "line_no"]),
    "ipi": ("IPI (E520)", _ID + ["ind_apur", "dt_ini", "dt_fin", "vl_sd_ant_ipi", "vl_deb_ipi", "vl_cred_ipi",
            "vl_od_ipi", "vl_oc_ipi", "vl_sc_ipi", "vl_sd_ipi", "file_id", "line_no"]),
    "ipi_cfop": ("IPI por CFOP (E510)", _ID + ["ind_apur", "dt_ini", "dt_fin", "cfop", "cst_ipi", "vl_cont_ipi",
                 "vl_bc_ipi", "vl_ipi", "file_id", "line_no"]),
    "ipi_ajustes": ("Ajustes IPI (E530)", _ID + ["dt_ini", "dt_fin", "ind_aj", "vl_aj", "cod_aj", "ind_doc", "num_doc",
                    "descr_aj", "file_id", "line_no"]),
    "ajustes": ("Ajustes (E111-E220-E311)", _ID + ["apuracao", "uf", "reg", "cod_aj_apur", "natureza",
                "descr_compl_aj", "vl_aj_apur", "file_id", "line_no"]),
    "obrigacoes": ("Obrigações (E116-E250-E316)", _ID + ["apuracao", "uf", "reg", "cod_or", "vl_or", "dt_vcto",
                   "cod_rec", "mes_ref", "num_proc", "ind_proc", "proc", "txt_compl", "file_id", "line_no"]),
    "declaratorios": ("Valores declaratórios (E115)", _ID + ["cod_inf_adic", "vl_inf_adic", "descr_compl_aj",
                      "file_id", "line_no"]),
    "cfop": ("Documentos por CFOP", _ID + ["tipo", "lado", "cfop", "cst_icms", "aliq_icms", "registros", "vl_opr",
             "vl_bc_icms", "vl_icms", "vl_icms_st", "vl_ipi"]),
    "conferencia": ("Conferência", _ID + ["apuracao", "item", "valor_apuracao", "valor_documentos", "diferenca",
                    "file_id", "line_no"]),
    "verificacoes": ("Verificações", _ID + ["apuracao", "uf", "registro", "verificacao", "esperado", "informado",
                     "diferenca", "status", "file_id", "line_no"]),
}

LABELS = {
    "competencia": "Competência", "cnpj_filial": "CNPJ filial", "nome_filial": "Filial", "uf_filial": "UF filial",
    "uf": "UF", "dt_ini": "Início", "dt_fin": "Fim", "line_no": "Linha", "file_id": "Arquivo", "reg": "Registro",
    "vl_tot_debitos": "Débitos pelos documentos", "vl_aj_debitos": "Ajustes de débito (documentos)",
    "vl_tot_aj_debitos": "Outros débitos (ajustes)", "vl_estornos_cred": "Estornos de créditos",
    "total_debitos": "Total de débitos", "vl_tot_creditos": "Créditos pelos documentos",
    "vl_aj_creditos": "Ajustes de crédito (documentos)", "vl_tot_aj_creditos": "Outros créditos (ajustes)",
    "vl_estornos_deb": "Estornos de débitos", "total_creditos": "Total de créditos do período",
    "vl_sld_credor_ant": "Saldo credor do período anterior", "vl_sld_apurado": "Saldo devedor apurado",
    "vl_tot_ded": "Deduções", "vl_icms_recolher": "ICMS a recolher",
    "vl_sld_credor_transportar": "Saldo credor a transportar", "deb_esp": "Débitos especiais",
    "ind_mov_st": "Movimento ST", "vl_sld_cred_ant_st": "Saldo credor anterior ST", "vl_devol_st": "Devoluções ST",
    "vl_ressarc_st": "Ressarcimentos ST", "vl_out_cred_st": "Outros créditos ST",
    "vl_aj_creditos_st": "Ajustes de crédito ST", "vl_retencao_st": "ICMS retido por ST",
    "vl_out_deb_st": "Outros débitos ST", "vl_aj_debitos_st": "Ajustes de débito ST",
    "vl_sld_dev_ant_st": "Saldo devedor ST", "vl_deducoes_st": "Deduções ST", "vl_icms_recol_st": "ICMS-ST a recolher",
    "vl_sld_cred_st_transportar": "Saldo credor ST a transportar", "deb_esp_st": "Débitos especiais ST",
    "ind_mov_fcp_difal": "Movimento DIFAL/FCP", "vl_sld_cred_ant_difal": "Saldo credor anterior DIFAL",
    "vl_tot_debitos_difal": "Débitos DIFAL", "vl_out_deb_difal": "Outros débitos DIFAL",
    "vl_tot_creditos_difal": "Créditos DIFAL", "vl_out_cred_difal": "Outros créditos DIFAL",
    "vl_sld_dev_ant_difal": "Saldo devedor DIFAL", "vl_deducoes_difal": "Deduções DIFAL",
    "vl_recol_difal": "DIFAL a recolher", "vl_sld_cred_transportar_difal": "Saldo credor DIFAL a transportar",
    "deb_esp_difal": "Débitos especiais DIFAL", "vl_sld_cred_ant_fcp": "Saldo credor anterior FCP",
    "vl_tot_deb_fcp": "Débitos FCP", "vl_out_deb_fcp": "Outros débitos FCP", "vl_tot_cred_fcp": "Créditos FCP",
    "vl_out_cred_fcp": "Outros créditos FCP", "vl_sld_dev_ant_fcp": "Saldo devedor FCP",
    "vl_deducoes_fcp": "Deduções FCP", "vl_recol_fcp": "FCP a recolher",
    "vl_sld_cred_transportar_fcp": "Saldo credor FCP a transportar", "deb_esp_fcp": "Débitos especiais FCP",
    "ind_apur": "Período IPI (0 mensal, 1 decendial)", "vl_sd_ant_ipi": "Saldo credor anterior IPI",
    "vl_deb_ipi": "Débitos IPI", "vl_cred_ipi": "Créditos IPI", "vl_od_ipi": "Outros débitos IPI",
    "vl_oc_ipi": "Outros créditos IPI", "vl_sc_ipi": "Saldo credor IPI", "vl_sd_ipi": "IPI a recolher",
    "cfop": "CFOP", "cst_ipi": "CST IPI", "vl_cont_ipi": "Valor contábil", "vl_bc_ipi": "Base IPI", "vl_ipi": "IPI",
    "ind_aj": "Tipo (0 débito, 1 crédito)", "vl_aj": "Valor do ajuste", "cod_aj": "Código do ajuste",
    "ind_doc": "Origem do documento", "num_doc": "Documento", "descr_aj": "Descrição",
    "apuracao": "Apuração", "cod_aj_apur": "Código do ajuste", "natureza": "Utilização do ajuste",
    "descr_compl_aj": "Descrição complementar", "vl_aj_apur": "Valor do ajuste", "cod_or": "Código da obrigação",
    "vl_or": "Valor a recolher", "dt_vcto": "Vencimento", "cod_rec": "Código de receita", "mes_ref": "Mês de referência",
    "num_proc": "Processo", "ind_proc": "Origem do processo", "proc": "Descrição do processo",
    "txt_compl": "Complemento", "cod_inf_adic": "Código da informação", "vl_inf_adic": "Valor",
    "tipo": "Entrada/Saída", "lado": "Lado na apuração", "cst_icms": "CST ICMS", "aliq_icms": "Alíquota ICMS",
    "registros": "Registros analíticos", "vl_opr": "Valor da operação", "vl_bc_icms": "Base ICMS", "vl_icms": "ICMS",
    "vl_icms_st": "ICMS-ST", "item": "Item conferido", "valor_apuracao": "Valor na apuração",
    "valor_documentos": "Soma dos documentos", "diferenca": "Diferença", "registro": "Registro",
    "verificacao": "Verificação", "esperado": "Esperado", "informado": "Informado", "status": "Situação",
}


def section(res: dict, key: str) -> pl.DataFrame:
    df = res.get(key)
    if not isinstance(df, pl.DataFrame) or df.height == 0:
        return pl.DataFrame()
    df = df.select([c for c in SECTIONS[key][1] if c in df.columns])
    order = [c for c in ("cnpj_filial", "competencia", "uf", "line_no", "cfop") if c in df.columns]
    return df.sort(order, nulls_last=True) if order and key != "cfop" else df


def describe(q: dict) -> dict[str, str]:
    out = {"Fonte": "SPED Fiscal (EFD ICMS/IPI) — Bloco E, valores como informados no arquivo"}
    if q.get("filiais"):
        out["Filiais (CNPJ)"] = ", ".join(q["filiais"])
    if q.get("comp_ini") or q.get("comp_fim"):
        out["Período"] = f"{q.get('comp_ini') or 'início'} a {q.get('comp_fim') or 'fim'}"
    out["Conferência"] = ("Débitos e créditos do E110 x soma do VL_ICMS dos analíticos C190, C590, D190, D590 e D730 "
                          "(CFOP 5/6/7 e 1605 = débito; 1/2/3 e 5605 = crédito). Não entram outros registros "
                          "(cupom fiscal C400/C490, CF-e SAT C800/C850, D300/D350, D400, D600/D690 etc.), que podem "
                          "explicar diferenças. IPI: E520 x E510 (CFOP 5/6/7 débito; 1/2/3 crédito).")
    out["Saldos credores"] = "Indicadores de saldo credor usam o último período de cada filial (e UF) selecionado."
    return out
