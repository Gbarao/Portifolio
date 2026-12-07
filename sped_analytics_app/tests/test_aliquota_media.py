"""Alíquota média efetiva (Σ imposto ÷ Σ base) por UF e empresa: ponderada, igual em qualquer tabela agregada e no total."""
import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.database import analytics
from app.database.aggregates import FATO
from app.database.engine import SpedDatabase
from tests import sample_data as sd

PAIRS = {"aliq_media_icms": ("vl_icms", "vl_bc_icms"), "aliq_media_icms_st": ("vl_icms_st", "vl_bc_icms_st"),
         "aliq_media_ipi": ("vl_ipi", "vl_bc_ipi"), "aliq_media_pis": ("vl_pis", "vl_bc_pis"),
         "aliq_media_cofins": ("vl_cofins", "vl_bc_cofins")}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    base = tmp_path_factory.mktemp("aliq")
    sd.write_scenario(base / "src")
    db = SpedDatabase(db_path=base / "t.duckdb", parquet_dir=base / "pq")
    db.import_paths([base / "src"], workers=1)
    with TestClient(create_app(db=db)) as c:
        yield {"c": c, "db": db}
    db.close()


def expected(db, group_sql, where="TRUE"):
    cols = ", ".join(f"100.0 * sum(CASE WHEN {b} > 0 THEN {v} ELSE 0 END) / nullif(sum({b}), 0) AS {k}" for k, (v, b) in PAIRS.items())
    rows = db.query(f"SELECT {group_sql} AS g, {cols} FROM {FATO} WHERE {where} GROUP BY 1").to_dicts()
    return {r["g"]: r for r in rows}


def test_aliquota_media_por_uf_fornecedor_e_empresa(env):
    db = env["db"]
    df = analytics.report(db, {}, None, ["uf_fornecedor", "raiz_filial"], None, list(PAIRS), sort={"by": "aliq_media_icms", "dir": "desc"})
    assert df["source"] in ("agg_filial", "agg_fornecedor")       # lê uma agregada, não a fato
    exp = expected(db, "coalesce(uf_fornecedor, '-') || '|' || raiz_cnpj_filial")
    got = {f"{r['uf_fornecedor'] or '-'}|{r['raiz_filial']}": r for r in df["df"].to_dicts()}
    assert set(got) == set(exp) and len(got) >= 3
    for k, r in got.items():
        for m in PAIRS:
            assert r[m] == pytest.approx(exp[k][m]) if exp[k][m] is not None else r[m] is None
    # ponderada: difere da média simples das alíquotas das linhas quando as bases são diferentes
    t = df["totals"]
    tot = expected(db, "1")[1]
    assert t["aliq_media_icms"] == pytest.approx(tot["aliq_media_icms"])
    assert 0 < t["aliq_media_icms"] < 25


def test_igual_na_fato_e_nas_agregadas(env):
    db = env["db"]
    for dims in (["uf_filial"], ["uf_fornecedor"], ["raiz_filial", "uf_fornecedor"], ["filial", "cfop"], ["ncm"],
                 ["uf_fornecedor", "ncm"], ["raiz_filial", "ncm"], ["ncm", "ex_tipi"]):
        a = analytics.aggregate(db, {}, None, dims, list(PAIRS) + ["pct_recuperavel"], limit=None)
        f = analytics.aggregate(db, {}, None, dims, list(PAIRS) + ["pct_recuperavel"], limit=None, source=FATO)
        key = lambda d: tuple(d[x] for x in dims)  # noqa: E731
        A, F = {key(r): r for r in a.to_dicts()}, {key(r): r for r in f.to_dicts()}
        assert A.keys() == F.keys()
        for k in A:
            for m in list(PAIRS) + ["pct_recuperavel"]:
                assert A[k][m] == pytest.approx(F[k][m]) if F[k][m] is not None else A[k][m] is None


def test_filtro_uf_fornecedor_e_api(env):
    c, db = env["c"], env["db"]
    o = c.get("/api/options").json()
    assert {x[0] for x in o["uf_forn"]} >= {"SP", "MG"}
    r = c.post("/api/report", json={"gf": {"ufs_fornecedor": ["SP"]}, "rows": ["raiz_filial"],
                                    "metrics": ["vl_contabil", "aliq_media_icms", "pct_recuperavel"], "limit": 100}).json()
    assert r["types"][r["columns"].index("aliq_media_icms")] == "pct"
    assert "aliq_media_icms" not in r["columnsMeta"] or not r["columnsMeta"].get("aliq_media_icms", {}).get("additive", False)
    exp = expected(db, "raiz_cnpj_filial", "uf_fornecedor = 'SP'")
    assert r["totals"]["aliq_media_icms"] == pytest.approx(expected(db, "1", "uf_fornecedor = 'SP'")[1]["aliq_media_icms"])
    assert len(exp) == len(r["rows"])
    # coluna por UF do fornecedor: cada célula é a alíquota média daquele cruzamento
    p = c.post("/api/report", json={"gf": {}, "rows": ["raiz_filial"], "col": "uf_fornecedor", "metrics": ["aliq_media_icms"], "limit": 100}).json()
    assert any("MG" in col for col in p["columns"]) and not any(col.startswith("TOTAL") for col in p["columns"])
    # filtro por valor sobre a alíquota média (HAVING) e ordenação
    h = c.post("/api/report", json={"gf": {}, "rows": ["uf_fornecedor"], "metrics": ["aliq_media_icms"],
                                    "having": [{"metric": "aliq_media_icms", "op": ">", "value": "0"}],
                                    "sort": {"by": "aliq_media_icms", "dir": "desc"}, "limit": 50}).json()
    vals = [row[h["columns"].index("aliq_media_icms")] for row in h["rows"]]
    assert vals == sorted(vals, reverse=True) and all(v > 0 for v in vals)
