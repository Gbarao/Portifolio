"""Gerenciamento do DuckDB local: esquema, importação em lote (paralela), deduplicação por hash,
substituição por retificadora, montagem incremental da base de saídas (arquivo a arquivo) e backup.

Desempenho: cada SPED Fiscal é lido uma vez (em paralelo), gera Parquet só com os documentos de saída e é montado
na base logo em seguida. Nada é remontado globalmente: importar acrescenta, retificar/remover apaga por arquivo, e as
agregadas são atualizadas apenas nas competências afetadas.
"""
from __future__ import annotations

import json
import logging
import multiprocessing as mp
import os
import shutil
import threading
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

import duckdb

from app import config
from app.database import aggregates, build
from app.parser import detector, sped_fiscal
from app.parser.normalizer import SCHEMAS

log = logging.getLogger("sped.engine")

_HERE = Path(__file__).resolve().parent

UF_IBGE = {"11": "RO", "12": "AC", "13": "AM", "14": "RR", "15": "PA", "16": "AP", "17": "TO", "21": "MA",
           "22": "PI", "23": "CE", "24": "RN", "25": "PB", "26": "PE", "27": "AL", "28": "SE", "29": "BA",
           "31": "MG", "32": "ES", "33": "RJ", "35": "SP", "41": "PR", "42": "SC", "43": "RS", "50": "MS",
           "51": "MT", "52": "GO", "53": "DF"}
RAW_SF = list(SCHEMAS)


# --------------------------------------------------------------------------------------
# Worker (nível de módulo para ser serializável no ProcessPool "spawn")
# --------------------------------------------------------------------------------------
def _parse_worker(args: tuple[str, int, str]) -> dict:
    path, file_id, out_dir = args
    t0 = time.perf_counter()
    try:
        counts = sped_fiscal.parse(path, file_id, Path(out_dir))
        return {"ok": True, "file_id": file_id, "counts": counts, "secs": time.perf_counter() - t0}
    except Exception as e:  # noqa: BLE001 — devolvido ao processo principal e registrado no log
        return {"ok": False, "file_id": file_id, "error": f"{type(e).__name__}: {e}"}


def _total_ram() -> int | None:
    """Memória física total em bytes (Linux/macOS via sysconf; Windows via GlobalMemoryStatusEx)."""
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        pass
    try:
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        ms = _MS()
        ms.dwLength = ctypes.sizeof(_MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):  # type: ignore[attr-defined]
            return int(ms.ullTotalPhys)
    except Exception:  # noqa: BLE001
        pass
    return None


def _memory_limit() -> str:
    """Teto de RAM do DuckDB. Em porcentagem, calculado sobre a RAM real (antes, no Windows, ficava fixo em 4 GB)."""
    v = config.DUCKDB_MEMORY_LIMIT
    if v.endswith("%"):
        total = _total_ram()
        if not total:
            return "4GB"
        return f"{max(1, int(total * float(v[:-1]) / 100 / 1024**2))}MB"
    return v


@dataclass
class ImportResult:
    arquivo: str
    acao: str
    mensagem: str = ""
    tipo: str = ""
    cnpj: str = ""
    competencia: str = ""
    file_id: int | None = None


@dataclass
class ImportSummary:
    resultados: list[ImportResult] = field(default_factory=list)
    competencias_reconsolidadas: list[str] = field(default_factory=list)
    segundos: float = 0.0

    def count(self, acao: str) -> int:
        return sum(1 for r in self.resultados if r.acao == acao)


class SpedDatabase:
    def __init__(self, db_path: str | Path | None = None, parquet_dir: str | Path | None = None):
        config.ensure_dirs()
        self.db_path = Path(db_path or config.DB_PATH)
        self.parquet_dir = Path(parquet_dir or config.PARQUET_DIR)
        self.parquet_dir.mkdir(parents=True, exist_ok=True)
        self.write_lock = threading.RLock()
        self._session_lock = threading.Lock()
        self.needs_rebuild = False
        self.con = self._connect()
        self._init_schema()
        if self.needs_rebuild:
            self._upgrade_rebuild()

    # ------------------------------------------------------------------ conexão
    def _connect(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(str(self.db_path))
        con.execute(f"SET threads = {int(config.DUCKDB_THREADS)}")
        con.execute(f"SET memory_limit = '{_memory_limit()}'")
        con.execute(f"SET temp_directory = '{str(config.TEMP_DIR).replace(chr(39), '')}'")
        con.execute("SET preserve_insertion_order = false")
        return con

    def cursor(self) -> duckdb.DuckDBPyConnection:
        """Cursor independente (seguro para leitura concorrente a partir de outras threads)."""
        return self.con.cursor()

    def close(self) -> None:
        try:
            self.con.close()
        except Exception:  # noqa: BLE001
            pass

    def _init_schema(self) -> None:
        with self.write_lock:
            # Versão da base: dado derivado. Se o esquema/lógica mudou, descarta e remonta a partir dos Parquet.
            self.con.execute("CREATE TABLE IF NOT EXISTS sys_meta (chave VARCHAR PRIMARY KEY, valor VARCHAR)")
            ver = self.con.execute("SELECT valor FROM sys_meta WHERE chave = 'fato_version'").fetchone()
            has_fato = self.con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
                                        [aggregates.FATO]).fetchone()[0] > 0
            if has_fato and (ver is None or ver[0] != aggregates.FATO_VERSION):
                for name, _, _ in aggregates.AGGREGATES:
                    self.con.execute(f"DROP TABLE IF EXISTS {name}")
                self.con.execute(f"DROP TABLE {aggregates.FATO}")
                self.con.execute(f"DROP TABLE IF EXISTS {build.CONF}")
                self.con.execute("DELETE FROM sf_depara") if self.con.execute(
                    "SELECT count(*) FROM information_schema.tables WHERE table_name = 'sf_depara'").fetchone()[0] else None
                self.needs_rebuild = True
            self.con.execute((_HERE / "schema.sql").read_text(encoding="utf-8"))
            for stmt in aggregates.ddl():
                self.con.execute(stmt)
            self.con.execute("INSERT OR REPLACE INTO sys_meta VALUES ('fato_version', ?)", [aggregates.FATO_VERSION])
            self.con.executemany("INSERT OR IGNORE INTO ref_uf_ibge VALUES (?, ?)", list(UF_IBGE.items()))
            self.con.executemany("INSERT OR IGNORE INTO ref_item_sintetico VALUES (?, ?)",
                                 list(config.ITEM_SINTETICO_POR_MODELO.items()))

    def _upgrade_rebuild(self) -> None:
        self.needs_rebuild = False
        if self.con.execute("SELECT count(*) FROM sys_arquivos_importados WHERE ativo").fetchone()[0] == 0:
            return
        msg = "Base de versão anterior detectada: remontando as saídas a partir dos arquivos já lidos..."
        log.warning(msg)
        print(msg, flush=True)
        r = self.rebuild_fato(None)
        print(f"Remontagem concluída: {r['linhas']} linhas em {r['segundos']:.1f}s", flush=True)

    # ------------------------------------------------------------------ util
    def query(self, sql: str, params: list | tuple | None = None):
        cur = self.cursor()
        try:
            return cur.sql(sql, params=list(params) if params else None).pl()
        finally:
            cur.close()

    def scalar(self, sql: str, params: list | tuple | None = None):
        cur = self.cursor()
        try:
            r = cur.execute(sql, params or []).fetchone()
            return r[0] if r else None
        finally:
            cur.close()

    def _log(self, arquivo: str, acao: str, mensagem: str = "") -> None:
        self.con.execute("INSERT INTO sys_log_importacao (arquivo, acao, mensagem) VALUES (?, ?, ?)",
                         [arquivo, acao, mensagem])

    # ------------------------------------------------------------------ importação
    def import_paths(self, paths: Iterable[str | Path], progress: Callable[[str, float], None] | None = None,
                     workers: int | None = None, reconsolidar: bool = True) -> ImportSummary:
        t0 = time.perf_counter()
        prog = progress or (lambda msg, frac: None)
        files: list[Path] = []
        for p in paths:
            files.extend(detector.discover_files(p))
        files = list(dict.fromkeys(f.resolve() for f in files))
        summary = ImportSummary()
        if not files:
            return summary
        workers = max(1, min(workers or config.PARSER_WORKERS, len(files)))
        ctx = mp.get_context("spawn")

        # Etapa 1: cabeçalho + hash (paralelo)
        prog(f"Identificando {len(files)} arquivo(s)...", 0.02)
        headers: list[dict] = []
        if workers > 1 and len(files) > 1:
            with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as ex:
                futs = {ex.submit(detector.inspect_file, str(f)): f for f in files}
                for i, fut in enumerate(as_completed(futs), 1):
                    headers.append(fut.result())
                    prog(f"Identificados {i}/{len(files)}", 0.02 + 0.13 * i / len(files))
        else:
            headers = [detector.inspect_file(str(f)) for f in files]

        # Etapa 2: decisão (duplicado / retificadora / ignorado)
        plan = self._plan_imports(headers, summary)
        if not plan:
            self._finish_log(summary)
            summary.segundos = time.perf_counter() - t0
            return summary

        # Etapa 3: leitura streaming -> Parquet (paralelo) e montagem de cada arquivo assim que fica pronto
        prog(f"Lendo {len(plan)} arquivo(s) em {workers} processo(s)...", 0.15)
        by_id = {h["file_id"]: h for h in plan}
        affected: set[str] = set()
        cnpjs: set[str] = set()

        def load(r: dict, i: int) -> None:
            h = by_id[r["file_id"]]
            prog(f"Montando as saídas ({i}/{len(plan)}): {Path(h['path']).name}", 0.15 + 0.75 * i / len(plan))
            res = ImportResult(arquivo=h["path"], acao="", tipo=h["tipo"], cnpj=h["cnpj"],
                               competencia=h["competencia"], file_id=h["file_id"])
            if not r["ok"]:
                self._drop_parquet(h["file_id"])
                res.acao, res.mensagem = "ERRO", r["error"]
            else:
                try:
                    t1 = time.perf_counter()
                    n = self._load_file(h, r["counts"])
                    res.acao = ("RELIDO" if h.get("reler") else "SUBSTITUIDO" if h.get("replace_ids")
                                else "IMPORTADO")
                    res.mensagem = (f"{r['counts'].get('_documentos', 0)} documentos de saída, {n} linhas na base, "
                                    f"{r['counts'].get('_linhas', 0)} linhas no arquivo, "
                                    f"{r['secs'] + time.perf_counter() - t1:.1f}s")
                    if h.get("reler"):
                        res.mensagem += " — relido com a versão atual do programa"
                    elif h.get("replace_ids"):
                        res.mensagem += f" — substituiu arquivo(s) {h['replace_ids']}"
                    affected.add(h["competencia"])
                    affected.update(h.get("replace_comps", []))
                    cnpjs.add(h["cnpj"])
                except Exception as e:  # noqa: BLE001
                    self._drop_parquet(h["file_id"])
                    res.acao, res.mensagem = "ERRO", f"{type(e).__name__}: {e}"
            summary.resultados.append(res)

        jobs = [(h["path"], h["file_id"], str(self.parquet_dir)) for h in plan]
        if workers > 1 and len(jobs) > 1:
            with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as ex:
                futs = [ex.submit(_parse_worker, j) for j in jobs]
                for i, fut in enumerate(as_completed(futs), 1):
                    load(fut.result(), i)
        else:
            for i, j in enumerate(jobs, 1):
                load(_parse_worker(j), i)

        self._finish_log(summary)
        if affected:
            prog("Atualizando os resumos do relatório...", 0.92)
            summary.competencias_reconsolidadas = self._refresh(
                sorted(affected), sorted(cnpjs), lambda m, f: prog(m, 0.92 + 0.07 * f))
        prog("Concluído", 1.0)
        summary.segundos = time.perf_counter() - t0
        return summary

    def _finish_log(self, summary: ImportSummary) -> None:
        with self.write_lock:
            for r in summary.resultados:
                self._log(r.arquivo, r.acao, r.mensagem)

    def _plan_imports(self, headers: list[dict], summary: ImportSummary) -> list[dict]:
        cur = self.cursor()
        known = {row[0]: (row[1], row[2]) for row in cur.execute(
            "SELECT hash_sha256, bool_or(ativo), max(CASE WHEN ativo THEN coalesce(versao_leitura, 1) END) "
            "FROM sys_arquivos_importados GROUP BY hash_sha256").fetchall()}
        active = {}
        for row in cur.execute("SELECT tipo_sped, cnpj, competencia, id_arquivo, finalidade "
                               "FROM sys_arquivos_importados WHERE ativo").fetchall():
            active.setdefault((row[0], row[1], row[2]), []).append((row[3], row[4]))
        cur.close()

        valid: list[dict] = []
        seen_hash: set[str] = set()
        for h in headers:
            name = h["path"]
            if not h["tipo"] or h["erro"]:
                summary.resultados.append(ImportResult(name, "IGNORADO", h["erro"] or "Não é arquivo SPED"))
                continue
            if h["tipo"] != detector.TIPO_FISCAL:
                summary.resultados.append(ImportResult(
                    name, "IGNORADO", "EFD-Contribuições — este programa lê apenas o SPED Fiscal (EFD ICMS/IPI)",
                    h["tipo"], h["cnpj"], h["competencia"]))
                continue
            ativo, versao = known.get(h["sha256"], (None, None))
            if ativo and (versao or 1) < sped_fiscal.PARSER_VERSION:
                h["reler"] = True   # mesmo arquivo, lido por versão anterior do programa: relê e substitui
            elif h["sha256"] in known:
                msg = "Arquivo idêntico já importado" + ("" if ativo else " (versão substituída)")
                summary.resultados.append(ImportResult(name, "DUPLICADO", msg, h["tipo"], h["cnpj"], h["competencia"]))
                continue
            if h["sha256"] in seen_hash:
                summary.resultados.append(ImportResult(name, "DUPLICADO", "Arquivo repetido no mesmo lote",
                                                       h["tipo"], h["cnpj"], h["competencia"]))
                continue
            seen_hash.add(h["sha256"])
            valid.append(h)

        # Um vencedor por (CNPJ, competência): retificadora > original; depois o mais recente no disco
        groups: dict[tuple, list[dict]] = {}
        for h in valid:
            groups.setdefault((h["tipo"], h["cnpj"], h["competencia"]), []).append(h)
        plan: list[dict] = []
        for key, items in groups.items():
            items.sort(key=lambda x: (x["finalidade"] == "RETIFICADORA", os.path.getmtime(x["path"])))
            win = items[-1]
            for loser in items[:-1]:
                summary.resultados.append(ImportResult(loser["path"], "IGNORADO",
                                                       f"Mesmo período/estabelecimento de {Path(win['path']).name} "
                                                       "(versão mais recente no lote prevalece)",
                                                       loser["tipo"], loser["cnpj"], loser["competencia"]))
            existing = active.get(key, [])
            if existing and win["finalidade"] == "ORIGINAL" and any(f == "RETIFICADORA" for _, f in existing):
                summary.resultados.append(ImportResult(win["path"], "IGNORADO",
                                                       "Já existe retificadora ativa para o período; original ignorada",
                                                       win["tipo"], win["cnpj"], win["competencia"]))
                continue
            win["replace_ids"] = [i for i, _ in existing]
            win["replace_comps"] = [key[2]] if existing else []
            plan.append(win)

        with self.write_lock:
            for h in plan:
                h["file_id"] = self.con.execute("SELECT nextval('seq_arquivo')").fetchone()[0]
        return plan

    def _parquet_files(self, file_id: int) -> list[Path]:
        return [self.parquet_dir / t / f"{file_id}.parquet" for t in RAW_SF]

    def _drop_parquet(self, file_id: int) -> None:
        for p in self._parquet_files(file_id):
            p.unlink(missing_ok=True)

    def _delete_file_rows(self, cur, file_id: int) -> None:
        for t in (aggregates.FATO, build.CONF, "sf_depara"):
            cur.execute(f"DELETE FROM {t} WHERE file_id = ?", [file_id])

    def _load_file(self, h: dict, counts: dict) -> int:
        """Grava o arquivo e monta as saídas dele numa única transação. Devolve as linhas gravadas na base."""
        fid = h["file_id"]
        with self.write_lock:
            cur = self.con.cursor()
            try:
                cur.execute("BEGIN TRANSACTION")
                try:
                    for old in h.get("replace_ids", []):
                        self._delete_file_rows(cur, old)
                        if h.get("reler"):   # o mesmo arquivo relido: o registro antigo sai (não é versão substituída)
                            cur.execute("DELETE FROM sys_arquivos_importados WHERE id_arquivo = ? AND hash_sha256 = ?",
                                        [old, h["sha256"]])
                        cur.execute("UPDATE sys_arquivos_importados SET ativo = FALSE, substituido_por = ?, "
                                    "data_substituicao = current_timestamp WHERE id_arquivo = ?", [fid, old])
                    n = build.build_file(cur, self.parquet_dir, {"file_id": fid, "competencia": h["competencia"],
                                                                 "cnpj": h["cnpj"], "nome": h["nome"], "uf": h["uf"]})
                    cur.execute(
                        "INSERT INTO sys_arquivos_importados (id_arquivo, hash_sha256, tipo_sped, cnpj, nome, uf, "
                        "competencia, dt_ini, dt_fin, finalidade, cod_ver, caminho_origem, tamanho_bytes, linhas, "
                        "documentos, versao_leitura) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [fid, h["sha256"], h["tipo"], h["cnpj"], h["nome"], h["uf"], h["competencia"],
                         h["dt_ini"] or None, h["dt_fin"] or None, h["finalidade"], h["cod_ver"], h["path"],
                         h["tamanho"], counts.get("_linhas", 0), counts.get("_documentos", 0),
                         sped_fiscal.PARSER_VERSION])
                    cur.execute("COMMIT")
                except Exception:
                    cur.execute("ROLLBACK")
                    raise
            finally:
                cur.close()
        for old in h.get("replace_ids", []):
            self._drop_parquet(old)
        return n

    def _refresh(self, competencias: list[str], cnpjs: list[str],
                 progress: Callable[[str, float], None] | None = None) -> list[str]:
        """De-para de códigos de item + agregadas das competências afetadas.

        Cada competência é atualizada na sua própria transação: a memória usada é a de um mês, não a da base
        inteira, e o banco é liberado entre um mês e outro (as telas continuam respondendo)."""
        with self.write_lock:
            cur = self.con.cursor()
            try:
                cur.execute("BEGIN TRANSACTION")
                try:
                    comps = sorted(set(competencias) | set(build.apply_depara(cur, cnpjs)))
                    cur.execute("COMMIT")
                except Exception:
                    cur.execute("ROLLBACK")
                    raise
            finally:
                cur.close()
        for i, comp in enumerate(comps, 1):
            if progress:
                progress(f"Atualizando os resumos do relatório ({i}/{len(comps)}): {comp}", i / max(1, len(comps)))
            with self.write_lock:
                cur = self.con.cursor()
                try:
                    cur.execute("CREATE OR REPLACE TEMP TABLE _scope (competencia VARCHAR)")
                    cur.execute("INSERT INTO _scope VALUES (?)", [comp])
                    cur.execute("SET preserve_insertion_order = true")  # mantém a ordenação física da carga
                    cur.execute("BEGIN TRANSACTION")
                    try:
                        for _, sql in aggregates.refresh_steps():
                            cur.execute(sql)
                        cur.execute("COMMIT")
                    except Exception:
                        cur.execute("ROLLBACK")
                        raise
                finally:
                    try:
                        cur.execute("SET preserve_insertion_order = false")
                    finally:
                        cur.close()
        return comps

    # ------------------------------------------------------------------ remontagem
    def rebuild_fato(self, competencias: list[str] | None = None,
                     progress: Callable[[str, float], None] | None = None) -> dict:
        """Remonta a base de saídas a partir dos Parquet já gerados (sem reler os TXT). None = todas as competências.
        Usado quando a versão da base muda ou a pedido (Arquivos > Remontar base)."""
        prog = progress or (lambda msg, frac: None)
        t0 = time.perf_counter()
        cur = self.cursor()
        sql = ("SELECT id_arquivo, competencia, cnpj, nome, uf, caminho_origem FROM sys_arquivos_importados "
               "WHERE ativo")
        params: list = []
        if competencias is not None:
            sql += " AND competencia IN (SELECT unnest(?::VARCHAR[]))"
            params.append(list(competencias))
        files = cur.execute(sql + " ORDER BY id_arquivo", params).fetchall()
        cur.close()
        sem_parquet: list[str] = []
        n = 0
        for i, (fid, comp, cnpj, nome, uf, path) in enumerate(files, 1):
            prog(f"Remontando ({i}/{len(files)}) {cnpj} {comp}", 0.9 * i / max(1, len(files)))
            if not (self.parquet_dir / "sf_doc" / f"{fid}.parquet").exists():
                sem_parquet.append(path or str(fid))
            with self.write_lock:
                c = self.con.cursor()
                try:
                    c.execute("BEGIN TRANSACTION")
                    try:
                        self._delete_file_rows(c, fid)
                        n += build.build_file(c, self.parquet_dir, {"file_id": fid, "competencia": comp, "cnpj": cnpj,
                                                                   "nome": nome, "uf": uf})
                        c.execute("COMMIT")
                    except Exception:
                        c.execute("ROLLBACK")
                        raise
                finally:
                    c.close()
        prog("Atualizando os resumos do relatório...", 0.95)
        comps = sorted({f[1] for f in files} | set(competencias or []))
        if competencias is None:   # inclui competências que ficaram sem arquivo
            comps = sorted(set(comps) | {r[0] for r in self.cursor().execute(
                f"SELECT DISTINCT competencia FROM {aggregates.AGGREGATES[0][0]}").fetchall()})
        comps = self._refresh(comps, sorted({f[2] for f in files}), lambda m, f: prog(m, 0.95 + 0.04 * f))
        return {"linhas": n, "segundos": time.perf_counter() - t0, "competencias": comps,
                "sem_parquet": sem_parquet}

    def outdated_files(self) -> list[dict]:
        """Arquivos ativos lidos por versão anterior da leitura (precisam ser relidos para trazer registros novos)."""
        cur = self.cursor()
        try:
            rows = cur.execute("SELECT id_arquivo, caminho_origem FROM sys_arquivos_importados WHERE ativo "
                               "AND coalesce(versao_leitura, 1) < ? ORDER BY id_arquivo",
                               [sped_fiscal.PARSER_VERSION]).fetchall()
        finally:
            cur.close()
        return [{"id": r[0], "caminho": r[1], "existe": bool(r[1]) and Path(r[1]).is_file()} for r in rows]

    def reread_outdated(self, progress: Callable[[str, float], None] | None = None,
                        workers: int | None = None) -> tuple[ImportSummary, list[str]]:
        """Relê, do caminho original, os arquivos lidos por versão anterior. Devolve o resumo e os caminhos ausentes."""
        files = self.outdated_files()
        faltam = [f["caminho"] or str(f["id"]) for f in files if not f["existe"]]
        paths = [f["caminho"] for f in files if f["existe"]]
        return (self.import_paths(paths, progress, workers) if paths else ImportSummary()), faltam

    # ------------------------------------------------------------------ gestão da base
    def list_files(self, somente_ativos: bool = True):
        where = "WHERE ativo" if somente_ativos else ""
        return self.query(f"SELECT id_arquivo, tipo_sped, cnpj, nome, competencia, finalidade, documentos, linhas, "
                          f"round(tamanho_bytes / 1048576.0, 2) AS tamanho_mb, data_importacao, ativo, "
                          f"substituido_por, caminho_origem FROM sys_arquivos_importados {where} "
                          f"ORDER BY competencia DESC, cnpj")

    def competencias(self) -> list[str]:
        cur = self.cursor()
        try:
            return [r[0] for r in cur.execute("SELECT DISTINCT competencia FROM sys_arquivos_importados "
                                              "WHERE ativo ORDER BY 1").fetchall()]
        finally:
            cur.close()

    def remove_files(self, file_ids: list[int], reconsolidar: bool = True) -> list[str]:
        comps: set[str] = set()
        cnpjs: set[str] = set()
        with self.write_lock:
            for fid in file_ids:
                row = self.con.execute("SELECT competencia, caminho_origem, cnpj FROM sys_arquivos_importados "
                                       "WHERE id_arquivo = ?", [fid]).fetchone()
                if not row:
                    continue
                comp, path, cnpj = row
                cur = self.con.cursor()
                try:
                    cur.execute("BEGIN TRANSACTION")
                    try:
                        self._delete_file_rows(cur, fid)
                        cur.execute("DELETE FROM sys_arquivos_importados WHERE id_arquivo = ?", [fid])
                        cur.execute("INSERT INTO sys_log_importacao (arquivo, acao, mensagem) VALUES (?, ?, ?)",
                                    [path, "REMOVIDO", f"Arquivo {fid} ({cnpj} {comp}) removido da base"])
                        cur.execute("COMMIT")
                    except Exception:
                        cur.execute("ROLLBACK")
                        raise
                finally:
                    cur.close()
                self._drop_parquet(fid)
                comps.add(comp)
                cnpjs.add(cnpj)
        if reconsolidar and comps:
            return self._refresh(sorted(comps), sorted(cnpjs))
        return sorted(comps)

    def remove_competencias(self, competencias: list[str], tipo: str | None = None,
                            cnpjs: list[str] | None = None) -> list[str]:
        sql = "SELECT id_arquivo FROM sys_arquivos_importados WHERE competencia IN (SELECT unnest(?))"
        params: list = [competencias]
        if cnpjs:
            sql += " AND cnpj IN (SELECT unnest(?))"
            params.append(cnpjs)
        cur = self.cursor()
        ids = [r[0] for r in cur.execute(sql, params).fetchall()]
        cur.close()
        self.remove_files(ids)
        return competencias

    def coverage_matrix(self):
        """Estabelecimentos (linhas) x competências (colunas): SF (arquivo importado) | '' (ausente)."""
        return self.query("""
            WITH sf AS (
                SELECT cnpj, competencia, arg_max(nome, competencia) AS nome, arg_max(uf, competencia) AS uf
                FROM sys_arquivos_importados WHERE ativo GROUP BY ALL
            ), filiais AS (SELECT cnpj, arg_max(nome, competencia) AS nome, arg_max(uf, competencia) AS uf FROM sf GROUP BY cnpj),
            comps AS (SELECT DISTINCT competencia FROM sf)
            SELECT f.cnpj, coalesce(f.nome, '') AS nome, coalesce(f.uf, '') AS uf, c.competencia,
                   CASE WHEN sf.cnpj IS NOT NULL THEN 'SF' ELSE '' END AS status
            FROM filiais f CROSS JOIN comps c
            LEFT JOIN sf ON sf.cnpj = f.cnpj AND sf.competencia = c.competencia
            ORDER BY f.cnpj, c.competencia
        """)

    def stats(self) -> dict:
        cur = self.cursor()
        try:
            r = cur.execute("""SELECT
                (SELECT count(*) FROM sys_arquivos_importados WHERE ativo),
                (SELECT count(DISTINCT left(cnpj, 8)) FROM sys_arquivos_importados WHERE ativo),
                (SELECT coalesce(sum(n_linhas), 0) FROM agg_filial),
                (SELECT count(DISTINCT cnpj_filial) FROM agg_filial),
                (SELECT count(DISTINCT competencia) FROM agg_filial),
                (SELECT count(*) FROM sys_arquivos_importados WHERE ativo AND coalesce(versao_leitura, 1) < ?)""",
                [sped_fiscal.PARSER_VERSION]).fetchone()
        finally:
            cur.close()
        size = self.db_path.stat().st_size if self.db_path.exists() else 0
        pq_size = sum(p.stat().st_size for p in self.parquet_dir.rglob("*.parquet"))
        return {"arquivos": r[0], "arquivos_sf": r[0], "arquivos_ec": 0, "empresas": r[1], "linhas_fato": r[2],
                "filiais": r[3], "competencias": r[4], "arquivos_reler": r[5], "db_mb": size / 1048576, "parquet_mb": pq_size / 1048576}

    def import_log(self, limit: int = 500):
        return self.query("SELECT data, acao, arquivo, mensagem FROM sys_log_importacao ORDER BY id DESC LIMIT ?",
                          [limit])

    # ------------------------------------------------------------------ sessão (auto-save)
    def session_get(self, chave: str, default=None):
        v = self.scalar("SELECT valor FROM sys_sessao WHERE chave = ?", [chave])
        return json.loads(v) if v else default

    def session_set(self, chave: str, valor) -> None:
        # Não usa write_lock: o salvamento automático da tela não pode esperar uma importação/reconsolidação longa
        # (requisições presas esgotam as conexões do navegador e a interface "congela").
        with self._session_lock:
            cur = self.cursor()
            try:
                cur.execute("INSERT OR REPLACE INTO sys_sessao VALUES (?, ?, current_timestamp)",
                            [chave, json.dumps(valor, ensure_ascii=False, default=str)])
            finally:
                cur.close()
        try:
            config.SESSION_PATH.write_text(json.dumps({chave: valor}, ensure_ascii=False, default=str),
                                           encoding="utf-8")
        except OSError:
            pass

    # ------------------------------------------------------------------ backup
    def backup(self, dest: str | Path | None = None, incluir_parquet: bool = False) -> Path:
        dest = Path(dest or config.BACKUP_DIR / f"backup_sped_{datetime.now():%Y%m%d_%H%M%S}.zip")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self.write_lock:
            self.con.execute("CHECKPOINT")
            with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as z:
                z.write(self.db_path, "sped_master.duckdb")
                if config.PRESETS_PATH.exists():
                    z.write(config.PRESETS_PATH, "user_presets.json")
                for p in config.SNAPSHOT_DIR.glob("*"):
                    z.write(p, f"snapshots/{p.name}")
                if incluir_parquet:
                    for p in self.parquet_dir.rglob("*.parquet"):
                        z.write(p, f"parquet_store/{p.relative_to(self.parquet_dir)}")
        return dest

    def restore(self, src: str | Path) -> None:
        src = Path(src)
        with zipfile.ZipFile(src) as z:
            names = z.namelist()
            if "sped_master.duckdb" not in names:
                raise ValueError("Backup inválido: sped_master.duckdb ausente")
            with self.write_lock:
                self.close()
                safety = self.db_path.with_suffix(f".antes_restauracao_{datetime.now():%Y%m%d_%H%M%S}.duckdb")
                if self.db_path.exists():
                    shutil.move(self.db_path, safety)
                wal = Path(str(self.db_path) + ".wal")
                wal.unlink(missing_ok=True)
                tmp = config.DATA_DIR / "_restore_tmp"
                shutil.rmtree(tmp, ignore_errors=True)
                z.extractall(tmp)
                shutil.move(tmp / "sped_master.duckdb", self.db_path)
                if (tmp / "user_presets.json").exists():
                    shutil.copy2(tmp / "user_presets.json", config.PRESETS_PATH)
                if (tmp / "snapshots").exists():
                    for p in (tmp / "snapshots").iterdir():
                        shutil.copy2(p, config.SNAPSHOT_DIR / p.name)
                if (tmp / "parquet_store").exists():
                    shutil.copytree(tmp / "parquet_store", self.parquet_dir, dirs_exist_ok=True)
                shutil.rmtree(tmp, ignore_errors=True)
                self.con = self._connect()
                self._init_schema()


_DB: SpedDatabase | None = None


def get_db() -> SpedDatabase:
    global _DB
    if _DB is None:
        _DB = SpedDatabase()
    return _DB
