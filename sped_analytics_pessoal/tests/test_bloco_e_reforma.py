"""Bloco E do SPED Fiscal (apuração ICMS/ST/DIFAL/IPI) e simulação da Reforma Tributária (CBS/IBS)."""
import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.database import bloco_e, reforma, saidas
from app.database.engine import SpedDatabase
from tests import sample_data as sd


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    base = tmp_path_factory.mktemp("be")
    sd.write_scenario(base / "src")
    db = SpedDatabase(db_path=base / "t.duckdb", parquet_dir=base / "pq")
    db.import_paths([base / "src"], workers=1)
    saidas.ensure(db)
    with TestClient(create_app(db=db)) as c:
        yield {"c": c, "db": db}
    db.close()


def _rows(sec: dict) -> list[dict]:
    return [dict(zip(sec["columns"], r)) for r in sec["rows"]]


# --------------------------------------------------------------------------------------------- Bloco E
def test_bloco_e_visao_geral(env):
    o = env["c"].get("/api/blocoe/overview").json()
    assert len(o["filiais"]) == 2 and o["competencias"] == ["2024-01", "2024-02"]
    assert o["pendentes"] == 0 and o["sem_bloco_e"] == 0


def test_bloco_e_apuracao_e_kpis(env):
    r = env["c"].post("/api/blocoe/query", json={}).json()
    ap = _rows(r["sections"]["apuracao"])
    assert len(ap) == 4
    a1 = next(x for x in ap if x["cnpj_filial"] == sd.CNPJ_A and x["competencia"] == "2024-01")
    assert a1["total_debitos"] == pytest.approx(166.0) and a1["total_creditos"] == pytest.approx(340.40)
    assert a1["vl_sld_credor_transportar"] == pytest.approx(274.40)
    k = r["kpis"]
    # A: credor (100 inicial -> 448,80 final); B: 120,60 a recolher por mês + ST 50 por mês
    assert k["icms_recolher"] == pytest.approx(241.20)
    assert k["sld_credor_inicial"] == pytest.approx(100.0)
    assert k["sld_credor_final"] == pytest.approx(448.80)       # último mês de cada filial, não a soma dos meses
    assert k["st_recolher"] == pytest.approx(100.0)
    assert k["ipi_creditos"] == pytest.approx(360.0) and k["ipi_sld_credor_final"] == pytest.approx(180.0)
    assert k["total_pagar"] == pytest.approx(341.20)
    assert k["entradas_sem_credito_valor"] == pytest.approx(320.0)   # uso e consumo (1556) sem ICMS
    assert r["divergencias"] == 0 and r["conf_diferencas"] == 0 and r["leiaute"] == []


def test_bloco_e_conferencia_ajustes_obrigacoes(env):
    r = env["c"].post("/api/blocoe/query", json={"filiais": [sd.CNPJ_B], "comp_ini": "2024-01",
                                                  "comp_fim": "2024-01"}).json()
    conf = _rows(r["sections"]["conferencia"])
    deb = next(x for x in conf if x["item"].startswith("Débitos ("))
    assert deb["valor_apuracao"] == deb["valor_documentos"] == pytest.approx(156.0)
    aj = _rows(r["sections"]["ajustes"])
    assert [(x["cod_aj_apur"], x["natureza"], x["vl_aj_apur"]) for x in aj] == [("RJ000001", "Outros débitos", 300.0)]
    ob = _rows(r["sections"]["obrigacoes"])
    assert sorted((x["apuracao"], x["uf"], x["vl_or"]) for x in ob) == [("ICMS próprio", "RJ", 120.6),
                                                                        ("ICMS-ST", "MG", 50.0)]
    st = _rows(r["sections"]["st"])
    assert st[0]["uf"] == "MG" and st[0]["vl_icms_recol_st"] == 50.0
    cf = _rows(r["sections"]["cfop"])
    assert {x["cfop"] for x in cf if x["tipo"] == "Saída"} == {"5102", "6102"}


def test_bloco_e_verificacao_aponta_divergencia(env, tmp_path):
    files = sd.write_scenario(tmp_path / "src")
    p = next(f for f in files if f.name == f"SPED_FISCAL_{sd.CNPJ_B}_2024-01.txt")
    txt = p.read_bytes().decode("latin-1")
    p.write_bytes(txt.replace("|E116|000|120,60|", "|E116|000|100,00|").encode("latin-1"))
    db = SpedDatabase(db_path=tmp_path / "t.duckdb", parquet_dir=tmp_path / "pq")
    try:
        db.import_paths([tmp_path / "src"], workers=1)
        res = bloco_e.analyze(db, {"filiais": [sd.CNPJ_B]})
        div = res["verificacoes"].filter(res["verificacoes"]["status"] != "OK").to_dicts()
        assert len(div) == 1 and div[0]["registro"] == "E116" and div[0]["diferenca"] == pytest.approx(-20.6)
    finally:
        db.close()


def test_bloco_e_excel(env):
    r = env["c"].post("/api/export/blocoe", json={}).json()
    assert r["path"].endswith(".xlsx")


# --------------------------------------------------------------------------------------------- Reforma
def test_classificacao_cfop():
    assert reforma.classify("saida", "5102") == ("Compra/venda", "normal", True)
    assert reforma.classify("saida", "5152")[2] is False                       # transferência
    assert reforma.classify("entrada", "1202")[1] == "devolucao"
    assert reforma.classify("saida", "5202")[1] == "devolucao"
    assert reforma.classify("entrada", "1556")[0] == "Uso e consumo"
    assert reforma.classify("saida", "5556")[1] == "devolucao"
    assert reforma.classify("saida", "7101")[2] is False                       # exportação
    assert reforma.classify("entrada", "3102")[2] is True                      # importação
    assert reforma.classify("entrada", "SERV")[2] is True                      # só EFD-Contribuições


def test_reforma_simulacao(env):
    c = env["c"]
    o = c.get("/api/reforma/overview").json()
    assert o["defaults"]["aliq_cbs"] == 10.5
    r = c.post("/api/reforma/simular", json={}).json()
    assert r["pronto"] and not r["vazio"]
    k = r["kpis"]
    cf = _rows(r["cfops"])
    bd = sum(x["base_debito"] for x in cf)
    bc = sum(x["base_credito"] for x in cf)
    assert k["cbs_debito"] == pytest.approx(bd * 0.105, abs=0.02)
    assert k["cbs_credito"] == pytest.approx(bc * 0.105, abs=0.02)
    # base = contábil − ICMS − ST − IPI − PIS − Cofins (padrão)
    v = next(x for x in cf if x["chave"] == "saida|6102")
    assert v["base"] == pytest.approx(v["vl_contabil"] - v["vl_icms"] - v["vl_icms_st"] - v["vl_ipi"] - v["vl_pis"]
                                      - v["vl_cofins"])
    # cenário atual: PIS/Cofins do Bloco M e IPI do E520; IPI zerado na simulação
    assert k["tem_efd"] and k["atual_pis_cofins"] > 0 and k["sim_ipi"] == 0
    m = _rows(r["mensal"])
    assert [x["competencia"] for x in m] == ["2024-01", "2024-02"]
    # saldo credor transportado: o saldo anterior de fevereiro é o saldo final de janeiro
    assert m[1]["cbs_saldo_anterior"] == pytest.approx(m[0]["cbs_saldo_credor"])
    assert k["variacao"] == pytest.approx(k["sim_total"] - k["atual_total"], abs=0.02)


def test_reforma_parametros_e_cfops(env):
    c = env["c"]
    base = c.post("/api/reforma/simular", json={}).json()["kpis"]
    r = c.post("/api/reforma/simular", json={"params": {"aliq_cbs": 21, "excluir_icms": False},
                                              "cfops": {"saida|6102": False}}).json()
    cf = {x["chave"]: x for x in _rows(r["cfops"])}
    assert cf["saida|6102"]["incluir"] is False and cf["saida|6102"]["base_debito"] == 0
    assert r["kpis"]["cbs_debito"] == pytest.approx(cf["saida|5102"]["base_debito"] * 0.21, abs=0.02)
    assert cf["saida|5102"]["base"] > 0 and base["cbs_debito"] != r["kpis"]["cbs_debito"]
    n = _rows(c.post("/api/reforma/ncm", json={}).json())
    assert {x["ncm"] for x in n} >= {"22030000", "11071010"}
    cerv = next(x for x in n if x["ncm"] == "22030000")
    assert cerv["cbs_liquida"] == pytest.approx(cerv["cbs_debito"] - cerv["cbs_credito"])
    ex = c.post("/api/export/reforma", json={}).json()
    assert ex["path"].endswith(".xlsx")
