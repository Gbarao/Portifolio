"""Testes ponta a ponta da base de saídas: importação (só SPED Fiscal), regras de montagem, várias empresas,
retificadora, remoção, de-para de códigos, conferência com o C190 e remontagem sem reler os TXT."""
from pathlib import Path

import pytest

from app.database import aggregates, analytics, build
from app.database.engine import SpedDatabase
from app.parser import detector
from tests import sample_data as sd

VALOR_ARQ = 999.0 + 1120.0 + 200.0          # NF5 (1 item) + NF6 (2 itens) + NF7 (NFC-e só com C190)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    base = tmp_path_factory.mktemp("sped")
    src = base / "src"
    files = sd.write_scenario(src)
    db = SpedDatabase(db_path=base / "t.duckdb", parquet_dir=base / "pq")
    summary = db.import_paths([src])
    yield {"db": db, "src": src, "files": files, "summary": summary, "base": base}
    db.close()


def q(db, sql, params=None):
    return db.query(sql, params).to_dicts()


def test_detector(env):
    sf = detector.read_header(env["src"] / f"SPED_FISCAL_{sd.CNPJ_A}_2024-01.txt")
    assert (sf.tipo, sf.cnpj, sf.competencia, sf.finalidade) == ("ICMS_IPI", sd.CNPJ_A, "2024-01", "ORIGINAL")


def test_importa_so_sped_fiscal(env):
    s = env["summary"]
    assert s.count("IMPORTADO") == 6 and s.count("ERRO") == 0
    ign = [r for r in s.resultados if r.acao == "IGNORADO"]
    assert len(ign) == 2 and all("apenas o SPED Fiscal" in r.mensagem for r in ign)     # EFD-Contribuições
    assert s.competencias_reconsolidadas == ["2024-01", "2024-02"]
    assert env["db"].import_paths([env["files"][0]]).resultados[0].acao == "DUPLICADO"


def test_sem_linhas_brutas_no_banco(env):
    db = env["db"]
    tabelas = {r[0] for r in db.con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    assert not {"sf_linhas", "ec_linhas", "sf_doc", "sf_c170", "fato_entradas_consolidadas"} & tabelas
    # os registros de saída ficam em Parquet (permite remontar sem reler os TXT)
    assert list((env["base"] / "pq" / "sf_doc").glob("*.parquet"))


def test_base_de_saidas(env):
    db = env["db"]
    assert db.scalar("SELECT count(*) FROM fato_saidas") == 6 * 4
    rows = q(db, "SELECT num_doc, sum(vl_contabil) AS v, count(*) AS n FROM fato_saidas "
                 f"WHERE competencia = '2024-01' AND cnpj_filial = '{sd.CNPJ_A}' GROUP BY 1 ORDER BY 1")
    assert [(r["num_doc"], float(r["v"]), r["n"]) for r in rows] == [("1005", 999.0, 1), ("1006", 1120.0, 2), ("1008", 200.0, 1)]
    # só saídas: CFOP 5/6, nenhum documento cancelado ou de entrada
    assert all(c[0] in "56" for (c,) in db.con.execute("SELECT DISTINCT cfop FROM fato_saidas").fetchall())
    assert db.scalar("SELECT count(*) FROM fato_saidas WHERE num_doc IN ('1001', '1002', '1003', '1004')") == 0
    # item com C170 tem NCM; NFC-e só com C190 não tem
    assert q(db, "SELECT DISTINCT cod_ncm FROM fato_saidas WHERE num_doc = '1005'") == [{"cod_ncm": "22030000"}]
    assert db.scalar("SELECT count(*) FROM fato_saidas WHERE num_doc = '1008' AND cod_ncm IS NOT NULL") == 0
    # com C170: valores do item como no arquivo; o frete do cabeçalho vai para o valor contábil (fecha com o C190)
    it = q(db, "SELECT num_item, vl_item, vl_bc_icms, vl_icms, vl_pis, vl_cofins, vl_contabil FROM fato_saidas "
               f"WHERE num_doc = '1006' AND competencia = '2024-01' AND cnpj_filial = '{sd.CNPJ_A}' ORDER BY num_item")
    assert [(float(x["vl_item"]), float(x["vl_bc_icms"]), float(x["vl_icms"]), float(x["vl_pis"]), float(x["vl_cofins"]),
             float(x["vl_contabil"])) for x in it] == [(1000.0, 1000.0, 120.0, 16.5, 76.0, 1018.18), (100.0, 0.0, 0.0, 1.65, 7.6, 101.82)]
    # EX TIPI do 0200 (vazio vira nulo)
    assert dict(db.con.execute("SELECT cod_item, any_value(ex_tipi) FROM fato_saidas WHERE cod_item IN ('P1','P2') "
                               "GROUP BY 1").fetchall()) == {"P1": None, "P2": "001"}


def test_pis_cofins_do_documento_rateado(env):
    db = env["db"]
    r = q(db, f"SELECT vl_pis, vl_cofins FROM fato_saidas WHERE num_doc = '1008' AND competencia = '2024-01' "
              f"AND cnpj_filial = '{sd.CNPJ_A}'")
    assert [(float(x["vl_pis"]), float(x["vl_cofins"])) for x in r] == [(3.3, 15.2)]


def test_destinatario_e_aliquota_media(env):
    db = env["db"]
    r = analytics.report(db, {}, None, ["uf_fornecedor", "fornecedor"], None, ["vl_contabil", "aliq_media_icms", "aliq_media_pis"])
    got = {(x["uf_fornecedor"], x["fornecedor"]): x for x in r["df"].to_dicts()}
    assert got[("MG", sd.F_C)]["aliq_media_icms"] == pytest.approx(12.0)
    assert got[("MG", sd.F_C)]["fornecedor__desc"] == "CLIENTE C LTDA"
    assert got[(None, build.SEM_PART)]["aliq_media_icms"] == pytest.approx(18.0)
    assert got[(None, build.SEM_PART)]["fornecedor__desc"].startswith("SEM PARTICIPANTE")
    assert got[("MG", sd.F_Y)]["aliq_media_icms"] is None            # saída sem base de ICMS
    assert r["totals"]["aliq_media_icms"] == pytest.approx(100 * 156 / 1200)
    assert r["totals"]["aliq_media_pis"] == pytest.approx(1.65)         # só itens com base de PIS (C170)
    assert r["totals"]["vl_contabil"] == pytest.approx(6 * VALOR_ARQ)


def test_varias_empresas(env):
    db = env["db"]
    r = analytics.report(db, {}, None, ["raiz_filial"], None, ["vl_contabil"])
    got = {x["raiz_filial"]: x["vl_contabil"] for x in r["df"].to_dicts()}
    assert got == {"11111111": pytest.approx(4 * VALOR_ARQ), "99999999": pytest.approx(2 * VALOR_ARQ)}
    t = analytics.totals(db, {"raizes_filial": ["99999999"]}, None, ["vl_contabil"])
    assert t["vl_contabil"] == pytest.approx(2 * VALOR_ARQ)
    assert db.stats()["empresas"] == 2


def test_agregadas_iguais_a_base(env):
    db = env["db"]
    for dims in (["filial", "cfop"], ["fornecedor"], ["item", "ncm"], ["fornecedor", "item"]):
        src = analytics.source_for(None, None, dims, ["vl_contabil", "vl_icms"])
        assert src.startswith("agg_"), dims
        a = analytics.aggregate(db, None, None, dims, ["vl_contabil", "vl_icms"], limit=None).sort(dims, nulls_last=True)
        b = analytics.aggregate(db, None, None, dims, ["vl_contabil", "vl_icms"], limit=None, source=aggregates.FATO).sort(
            dims, nulls_last=True)
        assert a.select(dims + ["vl_contabil", "vl_icms"]).equals(b.select(dims + ["vl_contabil", "vl_icms"])), dims


def test_conferencia_com_o_c190(env):
    r = build.conferencia(env["db"])
    assert r["notas"] == 18 and r["divergentes"] == 0


def test_retificadora_substitui_e_conferencia_aponta(env):
    """Retificadora troca só as linhas daquele arquivo; C170 que não fecha com o C190 aparece na conferência."""
    db = env["db"]
    antes = db.scalar("SELECT count(*) FROM fato_saidas")
    txt = sd.sped_fiscal(sd.CNPJ_C, "MG", "2024-02", cod_fin="1")
    txt = txt.replace("|1000,00|12,00|120,00|", "|1000,00|12,00|121,00|")      # ICMS do item ≠ C190
    p = env["base"] / "retif" / "SPED_RETIF.txt"
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(txt.encode("latin-1"))
    s = db.import_paths([p])
    assert [r.acao for r in s.resultados] == ["SUBSTITUIDO"]
    assert s.competencias_reconsolidadas == ["2024-02"]
    assert db.scalar("SELECT count(*) FROM fato_saidas") == antes
    assert db.scalar("SELECT count(*) FROM sys_arquivos_importados WHERE ativo") == 6
    r = build.conferencia(db)
    assert r["divergentes"] == 1
    d = r["docs"].to_dicts()[0]
    assert d["num_doc"] == "2006" and d["cnpj_filial"] == sd.CNPJ_C and d["rel_icms"] == pytest.approx(121.0)
    assert d["sped_icms"] == pytest.approx(120.0)
    # agregadas acompanham
    assert analytics.totals(db, None, None, ["vl_icms"])["vl_icms"] == pytest.approx(6 * 156 + 1)
    # original do mesmo período depois da retificadora é ignorada
    s2 = db.import_paths([next(f for f in env["files"] if f.name == f"SPED_FISCAL_{sd.CNPJ_C}_2024-02.txt")])
    assert s2.resultados[0].acao in ("DUPLICADO", "IGNORADO")


def test_depara_de_codigos_entre_periodos(env):
    """Arquivo novo com 0200 informando COD_ANT_ITEM: o código antigo das saídas anteriores passa a ter o código novo
    em 'Código Item Unificado' (sem reimportar os meses anteriores)."""
    db = env["db"]
    txt = sd.sped_fiscal(sd.CNPJ_A, "SP", "2024-03").replace("|P2|", "|P2N|").replace(
        "|0200|P2N|MALTE|||KG|", "|0200|P2N|MALTE||P2|KG|")
    p = env["base"] / "mar" / "SPED_MAR.txt"
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(txt.encode("latin-1"))
    s = db.import_paths([p])
    assert s.resultados[0].acao == "IMPORTADO"
    assert set(s.competencias_reconsolidadas) == {"2024-01", "2024-02", "2024-03"}
    got = q(db, f"SELECT DISTINCT competencia, cod_item, cod_item_unificado FROM fato_saidas WHERE cnpj_filial = '{sd.CNPJ_A}' "
                "AND cod_item IN ('P2', 'P2N') ORDER BY 1")
    assert [(g["competencia"], g["cod_item"], g["cod_item_unificado"]) for g in got] == [
        ("2024-01", "P2", "P2N"), ("2024-02", "P2", "P2N"), ("2024-03", "P2N", "P2N")]
    # outra filial (sem de-para) não muda
    assert db.scalar(f"SELECT count(*) FROM fato_saidas WHERE cnpj_filial = '{sd.CNPJ_B}' AND cod_item_unificado = 'P2N'") == 0
    r = analytics.report(db, {"filiais": [sd.CNPJ_A]}, None, ["item"], None, ["qtd"])
    assert {x["item"]: x["qtd"] for x in r["df"].to_dicts()}["P2N"] == pytest.approx(30.0)   # 10 kg x 3 meses


def test_remontagem_sem_reler_os_txt(env):
    db = env["db"]
    antes = db.query("SELECT * EXCLUDE (doc_key) FROM fato_saidas ORDER BY ALL")
    tot = analytics.totals(db, None, None, ["vl_contabil"])
    for f in env["src"].rglob("*.txt"):     # TXT originais não são necessários
        f.rename(f.with_suffix(".bak"))
    try:
        r = db.rebuild_fato(None)
        assert r["linhas"] == antes.height and not r["sem_parquet"]
    finally:
        for f in env["src"].rglob("*.bak"):
            f.rename(f.with_suffix(".txt"))
    assert db.query("SELECT * EXCLUDE (doc_key) FROM fato_saidas ORDER BY ALL").equals(antes)
    assert analytics.totals(db, None, None, ["vl_contabil"]) == tot


def test_versao_nova_remonta_ao_abrir(tmp_path):
    sd.write_scenario(tmp_path / "src")
    path, pq = tmp_path / "old.duckdb", tmp_path / "pq"
    db = SpedDatabase(db_path=path, parquet_dir=pq)
    db.import_paths([tmp_path / "src"], workers=1)
    n = db.scalar("SELECT count(*) FROM fato_saidas")
    db.con.execute("UPDATE sys_meta SET valor = 'velha' WHERE chave = 'fato_version'")
    db.close()
    db2 = SpedDatabase(db_path=path, parquet_dir=pq)
    try:
        assert db2.scalar("SELECT count(*) FROM fato_saidas") == n
        assert db2.scalar("SELECT sum(n_linhas) FROM agg_filial") == n
    finally:
        db2.close()


def test_remover_arquivos(env):
    db = env["db"]
    ids = [r[0] for r in db.con.execute("SELECT id_arquivo FROM sys_arquivos_importados WHERE ativo AND competencia = '2024-03'").fetchall()]
    db.remove_files(ids)
    assert db.scalar("SELECT count(*) FROM fato_saidas WHERE competencia = '2024-03'") == 0
    assert db.scalar("SELECT count(*) FROM agg_filial WHERE competencia = '2024-03'") == 0
    # sem o arquivo que trazia o de-para, os códigos voltam ao original
    assert db.scalar("SELECT count(*) FROM fato_saidas WHERE cod_item_unificado = 'P2N'") == 0
    assert not list(Path(env["base"] / "pq" / "sf_doc").glob(f"{ids[0]}.parquet"))
    db.remove_competencias(["2024-02"], cnpjs=[sd.CNPJ_C])
    assert db.scalar(f"SELECT count(*) FROM fato_saidas WHERE cnpj_filial = '{sd.CNPJ_C}' AND competencia = '2024-02'") == 0
    assert db.scalar("SELECT count(*) FROM fato_saidas_conf WHERE competencia = '2024-02' AND cnpj_filial = ?", [sd.CNPJ_C]) == 0
