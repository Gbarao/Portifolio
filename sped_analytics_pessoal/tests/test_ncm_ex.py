"""Filtro de NCM específicas (lista exata e inícios), EX TIPI (0200, EX_IPI) como dimensão/filtro e migração da base."""
import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.database import aggregates
from app.database.engine import SpedDatabase
from tests import sample_data as sd


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    base = tmp_path_factory.mktemp("ncm")
    sd.write_scenario(base / "src")
    db = SpedDatabase(db_path=base / "t.duckdb", parquet_dir=base / "pq")
    db.import_paths([base / "src"], workers=1)
    with TestClient(create_app(db=db)) as c:
        yield {"c": c, "db": db, "base": base}
    db.close()


def tot(c, gf, m="vl_contabil"):
    return c.post("/api/totals", json={"gf": gf, "metrics": [m]}).json()["totals"][m]


def rep(c, rows, gf=None, metrics=("vl_contabil",), **kw):
    return c.post("/api/report", json={"gf": gf or {}, "rows": rows, "metrics": list(metrics), "limit": 5000, **kw}).json()


def test_ex_tipi_na_fato_vem_do_0200(env):
    db = env["db"]
    got = dict(db.con.execute("SELECT cod_item, any_value(ex_tipi) FROM fato_entradas_consolidadas "
                              "WHERE cod_item IN ('P1', 'P2') GROUP BY 1").fetchall())
    assert got == {"P1": None, "P2": "001"}
    # vazio no arquivo vira nulo (nunca texto vazio)
    assert db.scalar("SELECT count(*) FROM fato_entradas_consolidadas WHERE ex_tipi = ''") == 0
    assert int(aggregates.FATO_VERSION) >= 4


def test_ncm_lista_exata_e_inicio(env):
    c = env["c"]
    todos = tot(c, {})
    p2 = tot(c, {"ncms": ["11071010"]})
    p1 = tot(c, {"ncms": ["2203.00.00"]})          # com pontos: só os dígitos valem
    assert 0 < p2 < todos and 0 < p1 < todos
    assert tot(c, {"ncm_prefixo": "1107"}) == pytest.approx(p2)           # início
    assert tot(c, {"ncm_prefixo": "1107; 2203"}) == pytest.approx(p1 + p2)  # vários inícios (OU)
    assert tot(c, {"ncms": ["11071010"], "ncm_prefixo": "2203"}) == pytest.approx(p1 + p2)  # exata + início (OU)
    assert tot(c, {"ncms": ["99999999"]}) == 0


def test_ex_tipi_dimensao_filtro_e_totais(env):
    c = env["c"]
    r = rep(c, ["ex_tipi"])
    ex = {row[r["columns"].index("ex_tipi")]: row[r["columns"].index("vl_contabil")] for row in r["rows"]}
    assert set(ex) == {None, "001"}
    assert sum(ex.values()) == pytest.approx(r["totals"]["vl_contabil"]) == pytest.approx(tot(c, {}))
    assert tot(c, {"ex_tipis": ["001"]}) == pytest.approx(ex["001"])
    # NCM + EX juntos (E) e NCM como dimensão junto do EX
    assert tot(c, {"ncms": ["11071010"], "ex_tipis": ["001"]}) == pytest.approx(ex["001"])
    assert tot(c, {"ncms": ["22030000"], "ex_tipis": ["001"]}) == 0
    r2 = rep(c, ["ncm", "ex_tipi"], gf={"ncm_prefixo": "11"})
    assert sum(row[r2["columns"].index("vl_contabil")] for row in r2["rows"]) == pytest.approx(ex["001"])


def test_opcoes_e_pis_do_relatorio_nao_muda(env):
    c = env["c"]
    o = c.get("/api/options").json()
    assert ["001"] == [x[0] for x in o["ex"]] and "11071010" in [x[0] for x in o["ncm"]]
    # filtrar por NCM não altera o fechamento: PIS do relatório = PIS do filtro nas métricas de totais
    r = rep(c, ["cfop"], gf={"ncms": ["11071010"]}, metrics=("vl_pis",))
    assert r["totals"]["vl_pis"] == pytest.approx(tot(c, {"ncms": ["11071010"]}, "vl_pis"))


def test_atualizar_versao_nao_exige_reimportar(env, tmp_path):
    """Base criada por versão anterior (sem a coluna e com FATO_VERSION antiga): ao abrir, é reconsolidada dos
    arquivos já importados, sem importar de novo."""
    sd.write_scenario(tmp_path / "src")
    path, pq = tmp_path / "old.duckdb", tmp_path / "pq"
    db = SpedDatabase(db_path=path, parquet_dir=pq)
    db.import_paths([tmp_path / "src"], workers=1)
    n = db.scalar("SELECT count(*) FROM fato_entradas_consolidadas")
    n_arq = db.scalar("SELECT count(*) FROM sys_arquivos_importados")
    for t, _, _ in aggregates.AGGREGATES:
        db.con.execute(f"DROP TABLE {t}")
    db.con.execute(f"DROP TABLE {aggregates.FATO}")
    db.con.execute("CREATE TABLE fato_entradas_consolidadas AS SELECT 1 AS competencia")   # esquema antigo qualquer
    db.con.execute("UPDATE sys_meta SET valor = '3' WHERE chave = 'fato_version'")
    db.close()
    db2 = SpedDatabase(db_path=path, parquet_dir=pq)       # abrir = migrar
    try:
        assert db2.scalar("SELECT count(*) FROM sys_arquivos_importados") == n_arq      # nada reimportado
        assert db2.scalar("SELECT count(*) FROM fato_entradas_consolidadas") == n
        assert db2.scalar("SELECT count(*) FROM fato_entradas_consolidadas WHERE ex_tipi = '001'") > 0
    finally:
        db2.close()
