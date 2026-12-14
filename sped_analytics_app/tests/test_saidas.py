"""Saídas do SPED Fiscal no Relatório dinâmico: base montada das linhas guardadas, sem reimportar."""
import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.database import analytics, saidas
from app.database.engine import SpedDatabase
from tests import sample_data as sd


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    base = tmp_path_factory.mktemp("saidas")
    sd.write_scenario(base / "src")
    db = SpedDatabase(db_path=base / "t.duckdb", parquet_dir=base / "pq")
    db.import_paths([base / "src"], workers=1)
    with TestClient(create_app(db=db)) as c:
        yield {"c": c, "db": db}
    db.close()


def wait_ready(c, timeout=60):
    import time
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = c.get("/api/saidas/status").json()
        if st["ready"]:
            return st
        assert not st.get("error"), st
        time.sleep(0.1)
    raise AssertionError("base de saídas não ficou pronta")


def q(db, sql):
    return db.query(sql).to_dicts()


def test_base_de_saidas(env):
    db = env["db"]
    r = saidas.ensure(db)
    assert r["refeita"] and r["linhas"] == 16          # por arquivo: NF5 (1 item) + NF6 (2 itens) + NF7 (1 C190)
    assert saidas.ensure(db)["refeita"] is False        # só refaz quando os arquivos mudam
    rows = q(db, "SELECT num_doc, sum(vl_contabil) AS v, count(*) AS n FROM fato_saidas "
                 "WHERE competencia = '2024-01' AND cnpj_filial = '11111111000191' GROUP BY 1 ORDER BY 1")
    # valor contábil por documento = VL_DOC do C100 (rateio contra o C190 fecha)
    assert [(r["num_doc"], float(r["v"]), r["n"]) for r in rows] == [("1005", 999.0, 1), ("1006", 1120.0, 2), ("1008", 200.0, 1)]
    # só saídas: CFOP 5/6, nenhum documento cancelado ou de entrada
    assert all(c[0] in "56" for (c,) in db.con.execute("SELECT DISTINCT cfop FROM fato_saidas").fetchall())
    assert db.scalar("SELECT count(*) FROM fato_saidas WHERE num_doc IN ('1001', '1004')") == 0
    # item com C170 tem NCM; NFC-e só com C190 não tem
    assert q(db, "SELECT DISTINCT cod_ncm FROM fato_saidas WHERE num_doc = '1005'") == [{"cod_ncm": "22030000"}]
    assert db.scalar("SELECT count(*) FROM fato_saidas WHERE num_doc = '1008' AND cod_ncm IS NOT NULL") == 0
    # com C170: valores do item exatamente como no arquivo; o frete do cabeçalho vai para o valor contábil (fecha com o C190)
    it = q(db, "SELECT num_item, vl_item, vl_bc_icms, vl_icms, vl_pis, vl_cofins, vl_contabil FROM fato_saidas "
               "WHERE num_doc = '1006' AND competencia = '2024-01' AND cnpj_filial = '11111111000191' ORDER BY num_item")
    assert [(float(x["vl_item"]), float(x["vl_bc_icms"]), float(x["vl_icms"]), float(x["vl_pis"]), float(x["vl_cofins"]),
             float(x["vl_contabil"])) for x in it] == [(1000.0, 1000.0, 120.0, 16.5, 76.0, 1018.18), (100.0, 0.0, 0.0, 1.65, 7.6, 101.82)]


def test_pis_cofins_do_documento_rateado(env):
    db = env["db"]
    saidas.ensure(db)
    # NFC-e sem C170: PIS/COFINS do C100 (3,30 / 15,20) vão para a linha do C190
    r = q(db, "SELECT vl_pis, vl_cofins FROM fato_saidas WHERE num_doc = '1008' AND competencia = '2024-01'")
    assert [(float(x["vl_pis"]), float(x["vl_cofins"])) for x in r] == [(3.3, 15.2)]
    assert float(db.scalar("SELECT sum(vl_pis) FROM fato_saidas WHERE num_doc = '1008'")) == pytest.approx(2 * 3.30)   # NF 1008 = filial A, 2 meses


def test_aliquota_media_por_uf_do_destinatario(env):
    db = env["db"]
    saidas.ensure(db)
    r = analytics.report(db, {}, None, ["uf_fornecedor", "fornecedor"], None, ["vl_contabil", "aliq_media_icms", "aliq_media_pis"],
                         base="saidas")
    assert r["source"] == "fato_saidas"
    got = {(x["uf_fornecedor"], x["fornecedor"]): x for x in r["df"].to_dicts()}
    assert got[("MG", sd.F_C)]["aliq_media_icms"] == pytest.approx(12.0)
    assert got[(None, saidas.SEM_PART)]["aliq_media_icms"] == pytest.approx(18.0)
    assert got[(None, saidas.SEM_PART)]["fornecedor__desc"].startswith("SEM PARTICIPANTE")
    assert got[("MG", sd.F_Y)]["aliq_media_icms"] is None            # saída sem base de ICMS
    assert r["totals"]["aliq_media_icms"] == pytest.approx(100 * 4 * 156 / (4 * 1200))
    assert r["totals"]["aliq_media_pis"] == pytest.approx(1.65)         # só itens com base de PIS (C170)
    assert r["totals"]["vl_contabil"] == pytest.approx(4 * 2319)


def test_api_saidas_nao_mexe_nas_entradas(env):
    c = env["c"]
    ent = c.post("/api/totals", json={"gf": {}, "metrics": ["vl_contabil"]}).json()["totals"]["vl_contabil"]
    sai = c.post("/api/totals", json={"gf": {}, "metrics": ["vl_contabil"], "base": "saidas"}).json()["totals"]["vl_contabil"]
    assert sai == pytest.approx(4 * 2319) and ent != pytest.approx(sai)
    assert c.post("/api/totals", json={"gf": {}, "metrics": ["vl_contabil"]}).json()["totals"]["vl_contabil"] == pytest.approx(ent)
    o = c.get("/api/options", params={"base": "saidas"}).json()
    assert {x[0] for x in o["cfop"]} == {"5102", "6102"} and "MG" in {x[0] for x in o["uf_forn"]}
    r = c.post("/api/report", json={"base": "saidas", "gf": {"ufs_fornecedor": ["MG"]}, "rows": ["raiz_filial"],
                                    "col": "cfop", "metrics": ["aliq_media_icms"], "limit": 100}).json()
    assert r["rowCount"] == 1 and any(col.startswith("6102") for col in r["columns"])
    d = c.post("/api/documents", json={"base": "saidas", "gf": {"competencias": ["2024-01"], "filiais": [sd.CNPJ_A]}}).json()
    assert sorted(x[d["columns"].index("num_doc")] for x in d["rows"]) == ["1005", "1006", "1008"]
    e = c.post("/api/export/report", json={"base": "saidas", "gf": {}, "rows": ["uf_fornecedor"], "metrics": ["aliq_media_icms"]}).json()
    assert "relatorio" in e["name"]


def test_refaz_quando_arquivos_mudam(env):
    db = env["db"]
    saidas.ensure(db)
    fid = db.scalar("SELECT min(id_arquivo) FROM sys_arquivos_importados WHERE tipo_sped = 'ICMS_IPI'")
    db.con.execute("DELETE FROM linhas_contagem WHERE file_id = ?", [fid])      # arquivo passa a "sem linhas"
    try:
        r = saidas.ensure(db)
        assert r["refeita"] and r["linhas"] == 12 and saidas.status(db)["sem_linhas"] == 1
    finally:
        db._count_lines(fid, "ICMS_IPI")
    assert saidas.ensure(db)["linhas"] == 16


def test_conferencia_com_o_c190(env):
    """A visão de saídas fecha, nota a nota, com os analíticos do próprio arquivo; diferença no arquivo é apontada."""
    c, db = env["c"], env["db"]
    r = c.get("/api/saidas/conferencia").json()
    assert r["notas"] == 12 and r["divergentes"] == 0 and r["sem_linhas"] == 0
    res = [dict(zip(r["resumo"]["columns"], x)) for x in r["resumo"]["rows"]]
    assert all(abs(x["rel_valor"] - x["sped_valor"]) < 0.005 and abs(x["rel_icms"] - x["sped_icms"]) < 0.005 for x in res)
    # arquivo com C170 que não fecha com o C190: o ICMS do item fica como está no C170 e a nota aparece na conferência
    fid = db.scalar("SELECT min(id_arquivo) FROM sys_arquivos_importados WHERE tipo_sped = 'ICMS_IPI'")
    ln = db.scalar("SELECT line_no FROM sf_linhas WHERE file_id = ? AND reg = 'C170' AND linha LIKE '|C170|1|P1||100,00000|UN|1000,00|%6102%'", [fid])
    old = db.scalar("SELECT linha FROM sf_linhas WHERE file_id = ? AND line_no = ?", [fid, ln])
    db.con.execute("UPDATE sf_linhas SET linha = ? WHERE file_id = ? AND line_no = ?", [old.replace("|12,00|120,00|", "|12,00|121,00|"), fid, ln])
    saidas.drop(db)                                       # linhas alteradas "por fora": remonta do zero
    try:
        wait_ready(c)
        r2 = c.get("/api/saidas/conferencia").json()
        assert r2["divergentes"] == 1
        d = dict(zip(r2["docs"]["columns"], r2["docs"]["rows"][0]))
        assert d["num_doc"] == "1006" and d["rel_icms"] == pytest.approx(121.0) and d["sped_icms"] == pytest.approx(120.0)
        assert c.post("/api/export/saidas-conferencia").json()["name"].startswith("conferencia_saidas")
    finally:
        db.con.execute("UPDATE sf_linhas SET linha = ? WHERE file_id = ? AND line_no = ?", [old, fid, ln])
        saidas.drop(db)


def test_montagem_em_segundo_plano_nao_trava_a_interface(env):
    """Enquanto uma operação longa segura a base (importação, reconsolidação...), as requisições respondem na hora:
    a base de saídas informa 'montando' com progresso e o salvamento da tela não espera."""
    import threading
    import time
    c, db = env["c"], env["db"]
    wait_ready(c)
    db.con.execute("DELETE FROM sys_meta WHERE chave = 'saidas_sig'")       # força remontagem
    release = threading.Event()

    def hold():
        with db.write_lock:                                                  # "importação longa"
            release.wait(10)
    th = threading.Thread(target=hold)
    th.start()
    try:
        time.sleep(0.1)
        t0 = time.time()
        st = c.get("/api/saidas/status").json()
        r = c.post("/api/report", json={"base": "saidas", "rows": ["cfop"], "metrics": ["vl_contabil"]})
        put = c.put("/api/state", json={"page": "arquivos"})
        files = c.get("/api/hub/files")
        assert time.time() - t0 < 3
        assert st["ready"] is False and st["building"] and "Aguardando" in st["msg"]
        assert r.status_code == 409 and "sendo montada" in r.json()["detail"]
        assert put.status_code == 200 and files.status_code == 200
    finally:
        release.set()
        th.join()
    assert wait_ready(c)["ready"]
    assert c.post("/api/report", json={"base": "saidas", "rows": ["cfop"], "metrics": ["vl_contabil"]}).status_code == 200


def test_importacao_durante_a_espera_nao_obriga_a_remontar(env):
    """v2.4.2: a assinatura dos arquivos é lida depois de obter o banco. Antes, um arquivo que terminava de importar
    enquanto a montagem esperava entrava na base, mas não na assinatura: a base pronta era tida como desatualizada
    e montada de novo (também ao reabrir o programa)."""
    import threading
    import time
    db = env["db"]
    f1, f2 = [r[0] for r in db.con.execute("SELECT id_arquivo FROM sys_arquivos_importados "
                                             "WHERE tipo_sped = 'ICMS_IPI' AND ativo ORDER BY 1 LIMIT 2").fetchall()]
    for f in (f1, f2):
        db.con.execute("DELETE FROM linhas_contagem WHERE file_id = ?", [f])     # dois arquivos "fora"
    assert saidas.ensure(db)["linhas"] == 8
    db._count_lines(f1, "ICMS_IPI")                                             # 1º arquivo "importado"
    db.write_lock.acquire()                                                     # 2º arquivo importando
    out = {}
    th = threading.Thread(target=lambda: out.update(saidas.ensure(db)))
    th.start()
    time.sleep(0.3)                                                             # montagem esperando o banco
    db._count_lines(f2, "ICMS_IPI")                                             # 2º arquivo concluído
    db.write_lock.release()
    th.join(30)
    assert out["refeita"] and out["linhas"] == 16
    assert saidas.request(db)["ready"] is True
    assert saidas.ensure(db)["refeita"] is False


def test_falha_na_montagem_nao_recomeca_em_ciclo(env, monkeypatch):
    """v2.4.2: se a montagem falha, as consultas seguintes não a recomeçam do zero sozinhas (antes: ciclo infinito);
    "Tentar novamente" (/api/saidas/retry) recomeça."""
    import time
    c, db = env["c"], env["db"]
    wait_ready(c)
    calls = []
    real = saidas._build_file

    def boom(cur, fids):
        calls.append(1)
        raise RuntimeError("Out of Memory (simulado)")
    monkeypatch.setattr(saidas, "_build_file", boom)
    saidas.drop(db)
    try:
        c.get("/api/saidas/status")
        for _ in range(100):
            st = c.get("/api/saidas/status").json()
            if st.get("error"):
                break
            time.sleep(0.05)
        assert "Out of Memory" in st["error"] and st["building"] is False
        for _ in range(5):
            assert c.get("/api/saidas/status").json()["error"]
            assert c.post("/api/report", json={"base": "saidas", "rows": ["cfop"],
                                               "metrics": ["vl_contabil"]}).status_code == 409
        time.sleep(0.2)
        assert len(calls) == 1
        monkeypatch.setattr(saidas, "_build_file", real)
        assert c.post("/api/saidas/retry").status_code == 200
        assert wait_ready(c)["ready"]
    finally:
        monkeypatch.setattr(saidas, "_build_file", real)
        saidas.retry()


def test_nao_monta_durante_importacao(env, monkeypatch):
    """v2.4.2: com importação em andamento, a montagem espera ela terminar (monta uma vez só, no fim)."""
    c, db = env["c"], env["db"]
    wait_ready(c)
    db.con.execute("DELETE FROM sys_meta WHERE chave = 'saidas_sig'")
    started = []
    monkeypatch.setattr(saidas, "_background", lambda d: started.append(1))
    db._busy += 1
    try:
        st = c.get("/api/saidas/status").json()
        assert st["ready"] is False and st["building"] and "Aguardando a importação" in st["msg"] and not started
    finally:
        db._busy -= 1
        monkeypatch.undo()
        saidas._BG["running"] = False
    assert wait_ready(c)["ready"]


def _snap(db):
    a = db.query("SELECT * FROM fato_saidas").sort(["file_id_sf", "doc_id", "origem", "num_item", "cod_item", "cfop",
                                                    "vl_contabil"], nulls_last=True)
    b = db.query("SELECT * FROM fato_saidas_conf").sort(["file_id", "doc_line"])
    return a, b


def test_montagem_incremental_igual_a_montar_do_zero(env):
    """v2.4.3: entra/sai arquivo → só ele é montado/apagado, e nomes/de-para das linhas existentes são atualizados;
    o resultado é idêntico a montar tudo do zero."""
    db = env["db"]
    saidas.ensure(db)
    fid = db.scalar("SELECT max(id_arquivo) FROM sys_arquivos_importados WHERE tipo_sped = 'ICMS_IPI' AND ativo")
    forn = db.scalar("SELECT max(cnpj_cpf_fornecedor) FROM fato_saidas WHERE length(cnpj_cpf_fornecedor) = 14")
    old_nome = db.scalar("SELECT razao_social FROM dim_fornecedor WHERE cnpj_cpf = ?", [forn])
    db.con.execute("DELETE FROM linhas_contagem WHERE file_id = ?", [fid])           # arquivo sai
    db.con.execute("UPDATE dim_fornecedor SET razao_social = 'NOME NOVO' WHERE cnpj_cpf = ?", [forn])
    try:
        r = saidas.ensure(db)
        assert r["refeita"] and r["arquivos"] == 0 and r["linhas"] == 12
        assert db.scalar("SELECT count(*) FROM fato_saidas WHERE file_id_sf = ?", [fid]) == 0
        assert db.scalar("SELECT count(*) FROM fato_saidas_conf WHERE file_id = ?", [fid]) == 0
        db._count_lines(fid, "ICMS_IPI")                                              # arquivo volta
        r = saidas.ensure(db)
        assert r["refeita"] and r["arquivos"] == 1 and r["linhas"] == 16
        assert db.scalar("SELECT count(*) FROM fato_saidas WHERE cnpj_cpf_fornecedor = ? "
                         "AND razao_social_fornecedor <> 'NOME NOVO'", [forn]) == 0
        inc = _snap(db)
        saidas.drop(db)
        assert saidas.ensure(db)["arquivos"] == 4
        full = _snap(db)
        assert inc[0].equals(full[0]) and inc[1].equals(full[1])
    finally:
        db.con.execute("UPDATE dim_fornecedor SET razao_social = ? WHERE cnpj_cpf = ?", [old_nome, forn])
        saidas.drop(db)
        saidas.ensure(db)


def test_montagem_interrompida_continua_de_onde_parou(env, monkeypatch):
    """v2.4.3: cada arquivo é gravado na sua transação — se a montagem parar no meio (falta de memória, programa
    fechado), o que já foi montado fica salvo e a próxima montagem faz só o que falta."""
    db = env["db"]
    saidas.drop(db)
    real, n = saidas._build_file, []

    def falha_no_terceiro(cur, fids):
        n.append(fids)
        if len(n) == 3:
            raise RuntimeError("Out of Memory (simulado)")
        real(cur, fids)
    monkeypatch.setattr(saidas, "_batch_budget", lambda cur: 1)                  # um arquivo por lote
    monkeypatch.setattr(saidas, "_build_file", falha_no_terceiro)
    with pytest.raises(RuntimeError):
        saidas.ensure(db)
    assert db.scalar("SELECT count(*) FROM fato_saidas_arquivos") == 2
    assert db.scalar("SELECT count(DISTINCT file_id_sf) FROM fato_saidas") == 2
    monkeypatch.setattr(saidas, "_build_file", real)
    r = saidas.ensure(db)
    assert r["arquivos"] == 2 and r["linhas"] == 16
    assert saidas.request(db)["ready"] is True


def test_lotes_pela_memoria_e_recuo_para_um_arquivo(env, monkeypatch):
    """v2.4.3: arquivos montados em lotes pelo orçamento de memória; se o lote estourar a memória, segue um por vez."""
    import duckdb
    db = env["db"]
    saidas.drop(db)
    real, lotes = saidas._build_file, []

    def oom_em_lote(cur, fids):
        lotes.append(list(fids))
        if len(fids) > 1:
            raise duckdb.OutOfMemoryException("Out of Memory Error (simulado)")
        real(cur, fids)
    monkeypatch.setattr(saidas, "_build_file", oom_em_lote)
    r = saidas.ensure(db)
    assert len(lotes[0]) == 4 and all(len(x) == 1 for x in lotes[1:]) and len(lotes) == 5
    assert r["arquivos"] == 4 and r["linhas"] == 16
    monkeypatch.setattr(saidas, "_build_file", real)
    saidas.drop(db)
    assert saidas.ensure(db)["linhas"] == 16
