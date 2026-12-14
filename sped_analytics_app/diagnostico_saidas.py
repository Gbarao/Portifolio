"""Diagnóstico da base de SAÍDAS (somente leitura: não altera nada).

Uso (com o programa FECHADO):  diagnostico_saidas.bat   ou   .venv\\Scripts\\python.exe diagnostico_saidas.py
Mostra, por UF e por estabelecimento, em que etapa as saídas param:
  arquivos SPED Fiscal ativos -> com linhas originais guardadas -> notas de saída (C100 IND_OPER=1) nas linhas
  -> arquivos montados na base de saídas -> linhas na base de saídas (e a UF gravada nelas).
Grava o resultado em diagnostico_saidas.txt (nesta pasta).
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from app import config  # noqa: E402
from app.database import saidas  # noqa: E402


def main() -> int:
    db = config.DB_PATH
    if not db.exists():
        print(f"Banco não encontrado: {db}")
        return 1
    try:
        con = duckdb.connect(str(db), read_only=True)
    except Exception as e:  # noqa: BLE001
        print("Não foi possível abrir o banco. Feche o programa e rode de novo.\n", e)
        return 1
    con.execute("SET enable_progress_bar = false")
    tabs = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    out: list[str] = []

    def p(s: str = "") -> None:
        print(s)
        out.append(s)

    p(f"Banco: {db}")
    meta = dict(con.execute("SELECT chave, valor FROM sys_meta").fetchall()) if "sys_meta" in tabs else {}
    sig = meta.get("saidas_sig", "")
    p(f"Versão da base de saídas: {meta.get('saidas_ver')}  |  assinatura gravada: "
      f"{(sig[:40] + '...') if sig else '(nenhuma)'}  ({sig.count(',') + 1 if sig else 0} arquivos)")
    p(f"Tabelas: fato_saidas={'fato_saidas' in tabs}  fato_saidas_arquivos={'fato_saidas_arquivos' in tabs}  "
      f"sf_linhas={'sf_linhas' in tabs}")

    ind = saidas._p("C100", "IND_OPER")
    done = ("SELECT file_id, linhas FROM fato_saidas_arquivos" if "fato_saidas_arquivos" in tabs
            else "SELECT NULL::BIGINT AS file_id, NULL::BIGINT AS linhas WHERE FALSE")
    fato = ("SELECT file_id_sf AS file_id, count(*) AS n, string_agg(DISTINCT coalesce(uf_filial, '?'), '/') AS ufs "
            "FROM fato_saidas GROUP BY 1" if "fato_saidas" in tabs
            else "SELECT NULL::BIGINT AS file_id, 0 AS n, '' AS ufs WHERE FALSE")
    con.execute(f"""CREATE TEMP TABLE diag AS
        WITH f AS (SELECT id_arquivo, cnpj, uf, competencia FROM sys_arquivos_importados
                   WHERE ativo AND tipo_sped = 'ICMS_IPI'),
        lc AS (SELECT file_id, sum(n) AS n, sum(n) FILTER (WHERE reg = 'C100') AS c100,
                      sum(n) FILTER (WHERE reg = 'C190') AS c190 FROM linhas_contagem GROUP BY 1),
        sl AS (SELECT file_id, count(*) AS c100_linhas,
                      count(*) FILTER (WHERE string_split(linha, '|')[{ind}] = '1') AS c100_saida
               FROM sf_linhas WHERE reg = 'C100' GROUP BY 1),
        dn AS ({done}), ft AS ({fato})
        SELECT f.uf, f.cnpj, f.competencia, f.id_arquivo,
               lc.file_id IS NOT NULL AS com_linhas, coalesce(lc.c100, 0) AS c100_contagem,
               coalesce(sl.c100_linhas, 0) AS c100_linhas, coalesce(sl.c100_saida, 0) AS notas_saida,
               dn.file_id IS NOT NULL AS montado, coalesce(dn.linhas, 0) AS linhas_montadas,
               coalesce(ft.n, 0) AS linhas_base, coalesce(ft.ufs, '') AS uf_na_base
        FROM f LEFT JOIN lc ON lc.file_id = f.id_arquivo LEFT JOIN sl ON sl.file_id = f.id_arquivo
        LEFT JOIN dn ON dn.file_id = f.id_arquivo LEFT JOIN ft ON ft.file_id = f.id_arquivo""")

    p("\nPOR UF (arquivos SPED Fiscal ativos)")
    p(f"{'UF':<4}{'arquivos':>9}{'c/linhas':>9}{'C100 cont.':>11}{'C100 linhas':>12}{'notas saída':>12}"
      f"{'montados':>9}{'linhas base':>12}  UF gravada na base")
    for r in con.execute("""SELECT uf, count(*), count(*) FILTER (WHERE com_linhas), sum(c100_contagem), sum(c100_linhas),
                                   sum(notas_saida), count(*) FILTER (WHERE montado), sum(linhas_base),
                                   string_agg(DISTINCT nullif(uf_na_base, ''), ' ')
                            FROM diag GROUP BY 1 ORDER BY 1""").fetchall():
        p(f"{str(r[0]):<4}{r[1]:>9}{r[2]:>9}{int(r[3]):>11}{int(r[4]):>12}{int(r[5]):>12}{r[6]:>9}{int(r[7]):>12}  "
          f"{r[8] or ''}")
    if "fato_saidas" in tabs:
        p("\nBASE DE SAÍDAS por UF da filial (o que o relatório mostra)")
        for r in con.execute("SELECT coalesce(uf_filial, '(vazio)'), count(DISTINCT cnpj_filial), count(*) "
                             "FROM fato_saidas GROUP BY 1 ORDER BY 1").fetchall():
            p(f"  {r[0]:<8} {r[1]:>5} estabelecimento(s) {r[2]:>12} linhas")

    p("\nARQUIVOS COM PROBLEMA (até 60): tem notas de saída nas linhas, mas nada na base de saídas")
    rows = con.execute("""SELECT uf, cnpj, competencia, id_arquivo, com_linhas, c100_contagem, c100_linhas, notas_saida,
                                 montado, linhas_montadas, linhas_base
                          FROM diag WHERE notas_saida > 0 AND linhas_base = 0 OR c100_contagem <> c100_linhas
                          ORDER BY uf, cnpj, competencia LIMIT 60""").fetchall()
    if not rows:
        p("  (nenhum)")
    for r in rows:
        p(f"  {r[0]} {r[1]} {r[2]} id={r[3]} com_linhas={r[4]} C100(cont/linhas)={r[5]}/{r[6]} "
          f"notas_saida={r[7]} montado={r[8]} linhas_montadas={r[9]} linhas_base={r[10]}")
    amostra = con.execute("SELECT id_arquivo FROM diag WHERE notas_saida > 0 AND linhas_base = 0 LIMIT 1").fetchone()
    if amostra:
        fid = amostra[0]
        p(f"\nAMOSTRA do arquivo id={fid} (início das primeiras linhas C100/C170/C190):")
        for r in con.execute(f"""SELECT line_no, reg, doc_line, left(linha, 60) FROM sf_linhas WHERE file_id = {fid}
                                 AND reg IN ('C100', 'C170', 'C190') ORDER BY line_no LIMIT 8""").fetchall():
            p(f"  {r}")
    # ---------------------------------------------------------------- itens (C170) das notas de saída
    p("\nITENS (C170) por UF: a que nota cada C170 está ligado nas linhas guardadas")
    con.execute(f"""CREATE TEMP TABLE d AS SELECT file_id, line_no, string_split(linha, '|')[{ind}] AS ind
                    FROM sf_linhas WHERE reg = 'C100'""")
    con.execute("""CREATE TEMP TABLE i AS
        SELECT c.file_id, c.doc_line, coalesce(d.ind, CASE WHEN c.doc_line IS NULL THEN 'sem_pai' ELSE 'pai_nao_C100' END)
                   AS tipo, count(*) AS n
        FROM sf_linhas c LEFT JOIN d ON d.file_id = c.file_id AND d.line_no = c.doc_line
        WHERE c.reg = 'C170' GROUP BY ALL""")
    p(f"{'UF':<4}{'C170 total':>12}{'em entrada':>12}{'em SAÍDA':>12}{'notas saída c/C170':>20}{'sem pai/outro':>15}"
      f"{'linhas base c/item':>20}")
    for r in con.execute("""
        WITH a AS (SELECT id_arquivo, uf FROM sys_arquivos_importados WHERE ativo AND tipo_sped = 'ICMS_IPI'),
        x AS (SELECT a.uf, sum(i.n) AS tot, sum(i.n) FILTER (WHERE i.tipo = '0') AS ent,
                     sum(i.n) FILTER (WHERE i.tipo = '1') AS sai, count(*) FILTER (WHERE i.tipo = '1') AS docs_sai,
                     sum(i.n) FILTER (WHERE i.tipo NOT IN ('0', '1')) AS orf
              FROM i JOIN a ON a.id_arquivo = i.file_id GROUP BY 1),
        b AS (SELECT uf_filial AS uf, count(*) FILTER (WHERE NOT flag_item_sintetico) AS com_item FROM fato_saidas GROUP BY 1)
        SELECT a.uf, coalesce(x.tot, 0), coalesce(x.ent, 0), coalesce(x.sai, 0), coalesce(x.docs_sai, 0),
               coalesce(x.orf, 0), coalesce(b.com_item, 0)
        FROM (SELECT DISTINCT uf FROM a) a LEFT JOIN x ON x.uf = a.uf LEFT JOIN b ON b.uf = a.uf ORDER BY 1""").fetchall():
        p(f"{str(r[0]):<4}{int(r[1]):>12}{int(r[2]):>12}{int(r[3]):>12}{int(r[4]):>20}{int(r[5]):>15}{int(r[6]):>20}")
    # estrutura (só registro e nº de linha, sem conteúdo) de uma nota de saída de SP e de PE
    for uf in ("SP", "PE"):
        r = con.execute(f"""SELECT d.file_id, d.line_no FROM d JOIN sys_arquivos_importados a ON a.id_arquivo = d.file_id
                            AND a.ativo AND a.uf = '{uf}' WHERE d.ind = '1' LIMIT 1""").fetchone()
        if r:
            seq = con.execute(f"""SELECT reg || '(' || coalesce(CAST(doc_line AS VARCHAR), '-') || ')' FROM sf_linhas
                                  WHERE file_id = {r[0]} AND line_no BETWEEN {r[1]} AND {r[1] + 12} ORDER BY line_no""").fetchall()
            p(f"\nEstrutura de uma nota de saída {uf} (registro(linha do pai)), a partir da linha {r[1]}:")
            p("  " + " ".join(x[0] for x in seq))
    con.close()
    (HERE / "diagnostico_saidas.txt").write_text("\n".join(out), encoding="utf-8")
    print(f"\nResultado gravado em {HERE / 'diagnostico_saidas.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
