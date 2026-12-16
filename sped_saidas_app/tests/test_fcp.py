"""FCP em colunas próprias (C191: próprio, ST, retido), C101/D101 (DIFAL), descrição do C170 como dimensão e releitura
de arquivos lidos por versão anterior da leitura do TXT."""
import pytest

from app.database import analytics as A
from app.database.engine import SpedDatabase
from app.parser import sped_fiscal
from tests import sample_data as sd

NF6 = "|C100|1|0|FC|55|00|1|"            # venda interestadual com 2 itens (1018,18 + 101,82)
NF7_C190 = "|C190|000|5102|18,00|200,00|"  # NFC-e só com C190
ITEM_NF6 = "|C170|1|P1||100,00000|UN|1000,00|"


def _arquivo(dest):
    txt = sd.sped_fiscal(sd.CNPJ_A, "SP", "2024-01")
    out = []
    for ln in txt.splitlines(keepends=True):
        if ln.startswith(ITEM_NF6):
            ln = ln.replace(ITEM_NF6, "|C170|1|P1|CERVEJA LATA 350ML LOTE 7|100,00000|UN|1000,00|")
        out.append(ln)
        if ln.startswith(NF6):
            out.append("|C101|5,00|20,00|3,00|\r\n")
        if ln.startswith(NF7_C190):
            out.append("|C191|2,00|0,00|1,50|\r\n")
    txt = "".join(out)
    if NF6 not in txt or NF7_C190 not in txt or "LOTE 7" not in txt:
        raise AssertionError("cenário de teste mudou")
    dest.mkdir(parents=True, exist_ok=True)
    p = dest / f"SPED_FISCAL_{sd.CNPJ_A}_2024-01.txt"
    p.write_text(txt, encoding="latin-1")
    return p


@pytest.fixture
def db(tmp_path):
    d = SpedDatabase(db_path=tmp_path / "t.duckdb", parquet_dir=tmp_path / "pq")
    yield d
    d.close()


def _nota(db, num):
    return db.query("SELECT * FROM fato_saidas WHERE num_doc = ? ORDER BY vl_contabil DESC", [num]).to_dicts()


def test_c101_rateado_pela_nota_e_fcp_retido(db, tmp_path):
    p = _arquivo(tmp_path / "src")
    assert db.import_paths([p], workers=1).count("IMPORTADO") == 1
    nf6 = _nota(db, "1006")
    assert len(nf6) == 2
    assert sum(float(r["vl_fcp_uf_dest"]) for r in nf6) == pytest.approx(5.0)
    assert sum(float(r["vl_icms_uf_dest"]) for r in nf6) == pytest.approx(20.0)
    assert sum(float(r["vl_icms_uf_rem"]) for r in nf6) == pytest.approx(3.0)
    assert [float(r["vl_fcp_uf_dest"]) for r in nf6] == [4.55, 0.45]       # pelo valor contábil, centavos na maior
    nf7 = _nota(db, "1008")
    assert (float(nf7[0]["vl_fcp"]), float(nf7[0]["vl_fcp_ret"]), nf7[0]["vl_fcp_uf_dest"]) == (2.0, 1.5, None)
    # métricas separadas no relatório (agregadas e fato dão o mesmo total)
    m = ["vl_icms_st", "vl_fcp", "vl_fcp_st", "vl_fcp_ret", "vl_fcp_uf_dest", "vl_icms_uf_dest", "vl_icms_uf_rem"]
    t = A.totals(db, None, None, m)
    assert (t["vl_fcp"], t["vl_fcp_ret"], t["vl_fcp_uf_dest"], t["vl_icms_uf_dest"], t["vl_icms_uf_rem"]) == \
        (2.0, 1.5, 5.0, 20.0, 3.0)
    assert A.source_for(None, None, [], m) != "fato_saidas"
    docs = A.documents(db, None, None, [("cfop", "6102")]).to_dicts()
    assert docs[0]["vl_fcp_uf_dest"] == pytest.approx(5.0)


def test_descricao_do_c170_como_dimensao(db, tmp_path):
    db.import_paths([_arquivo(tmp_path / "src")], workers=1)
    df = A.aggregate(db, None, None, ["descr_compl"], ["vl_contabil"], limit=None)
    vals = {r["descr_compl"]: r["vl_contabil"] for r in df.to_dicts()}
    assert vals["CERVEJA LATA 350ML LOTE 7"] == pytest.approx(1018.18)
    assert A.source_for(None, None, ["descr_compl"], ["vl_contabil"]) == "fato_saidas"   # fora das agregadas


def test_reimportar_arquivo_lido_por_versao_anterior_rele(db, tmp_path, monkeypatch):
    p = _arquivo(tmp_path / "src")
    monkeypatch.setattr(sped_fiscal, "PARSER_VERSION", 1)
    db.import_paths([p], workers=1)
    monkeypatch.setattr(sped_fiscal, "PARSER_VERSION", 2)
    assert db.stats()["arquivos_reler"] == 1
    assert [f["existe"] for f in db.outdated_files()] == [True]
    n = db.scalar("SELECT count(*) FROM fato_saidas")
    s, faltam = db.reread_outdated(workers=1)
    assert faltam == [] and [r.acao for r in s.resultados] == ["RELIDO"]
    assert db.scalar("SELECT count(*) FROM fato_saidas") == n
    assert db.scalar("SELECT count(*) FROM sys_arquivos_importados") == 1
    assert db.scalar("SELECT max(versao_leitura) FROM sys_arquivos_importados") == 2
    assert db.stats()["arquivos_reler"] == 0
    # já na versão atual: volta a ser duplicado
    assert db.import_paths([p], workers=1).resultados[0].acao == "DUPLICADO"
    assert db.scalar("SELECT sum(n_linhas) FROM agg_filial") == n


def test_numero_da_nota_como_dimensao(db, tmp_path):
    db.import_paths([_arquivo(tmp_path / "src")], workers=1)
    r = A.report(db, None, None, ["filial", "num_doc", "serie", "dt_doc", "chave"], None, ["vl_contabil", "vl_fcp"],
                 limit=None)
    assert r["totals"]["vl_contabil"] == pytest.approx(sum(float(x) for (x,) in db.con.execute(
        "SELECT vl_contabil FROM fato_saidas").fetchall()))
    df = A.aggregate(db, None, None, ["num_doc", "dt_doc"], ["vl_contabil"], limit=None).to_dicts()
    got = {(x["num_doc"], x["dt_doc"]): x["vl_contabil"] for x in df}
    assert got[("1006", "2024-01-16")] == pytest.approx(1120.0)
    assert got[("1008", "2024-01-17")] == pytest.approx(200.0)
    assert A.source_for(None, None, ["num_doc"], ["vl_contabil"]) == "fato_saidas"
    # drill a partir da nota
    docs = A.documents(db, None, None, [("num_doc", "1006")]).to_dicts()
    assert [d["num_doc"] for d in docs] == ["1006"]
