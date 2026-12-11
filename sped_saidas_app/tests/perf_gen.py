"""Gera arquivos SPED Fiscal volumosos (teste de desempenho).

python -m tests.perf_gen DESTINO N_DOCS_SAIDA N_FILIAIS [N_COMPETENCIAS]

Cada arquivo traz N_DOCS_SAIDA notas de saída (IND_OPER=1, 3 itens cada) e o
mesmo número de notas de entrada (IND_OPER=0), que o programa deve ignorar.
"""
import random
import sys
from pathlib import Path

from tests.sample_data import line, money

ITENS = [(f"I{i:05d}", f"ITEM {i}", random.choice(["00", "04", "07"]), f"{22030000 + i % 500:08d}")
         for i in range(2000)]
PART = [f"{70000000 + i:08d}0001{i % 90 + 10:02d}" for i in range(500)]


def chave(f: int, n: int, comp: str, oper: str) -> str:
    return f"35{comp[2:4]}{comp[5:7]}{PART[n % 500]}55001{n:09d}{oper}{f:04d}{n % 10000:04d}0"[:44]


def gen_file(dest: Path, ndocs: int, f: int, comp: str) -> None:
    m, a = comp[5:7], comp[:4]
    rnd = random.Random(f * 100 + int(m))
    cnpj = f"99999999{f + 1:04d}{f % 90 + 10:02d}"
    with open(dest / f"SF_{cnpj}_{comp}.txt", "w", encoding="latin-1", newline="") as sf:
        sf.write(line("0000", "017", "0", f"01{m}{a}", f"28{m}{a}", f"FILIAL {f}", cnpj, "", "SP", "1",
                      "3550308", "", "", "A", "1"))
        for i, c in enumerate(PART):
            sf.write(line("0150", f"P{i}", f"CLIENTE {i}", "1058", c, "", "", "3550308" if i % 3 else "3304557",
                          "", "", "", "", ""))
        for c, d, t, n in ITENS:
            sf.write(line("0200", c, d, "", "", "UN", t, n, "", "", "", "18,00", ""))
        sf.write(line("C001", "0"))
        for n in range(ndocs * 2):
            oper = "1" if n % 2 == 0 else "0"
            k = chave(f, n, comp, oper)
            items = [(ITENS[rnd.randrange(2000)], rnd.randint(1, 50), round(rnd.uniform(1, 300), 2)) for _ in range(3)]
            tot = sum(q * p for _, q, p in items)
            cfop = ("5102" if n % 3 else "6102") if oper == "1" else "1102"
            sf.write(line("C100", oper, "0" if oper == "1" else "1", f"P{n % 500}", "55", "00", "1", n, k,
                          f"05{m}{a}", f"06{m}{a}", money(tot), "0", "0,00", "0,00", money(tot), "0", "0,00", "0,00",
                          "0,00", money(tot), money(tot * 0.18), "0,00", "0,00", "0,00", money(tot * 0.0165),
                          money(tot * 0.076), "", ""))
            for j, ((c, d, t, nc), q, p) in enumerate(items, 1):
                v = q * p
                sf.write(line("C170", j, c, "", f"{q},00000", "UN", money(v), "0,00", "0", "000", cfop, "",
                              money(v), "18,00", money(v * 0.18), "0,00", "0,00", "0,00", "0", "49", "", "0,00",
                              "0,00", "0,00", "01", money(v), "1,6500", "", "", money(v * 0.0165),
                              "01", money(v), "7,6000", "", "", money(v * 0.076), ""))
            sf.write(line("C190", "000", cfop, "18,00", money(tot), money(tot), money(tot * 0.18), "0,00",
                          "0,00", "0,00", "0,00", ""))
        sf.write(line("C990", "0"))
        sf.write(line("9999", "0"))


def gen(dest: Path, ndocs: int, nfil: int, ncomp: int = 1) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for c in range(ncomp):
        comp = f"2024-{c + 1:02d}"
        for f in range(nfil):
            gen_file(dest, ndocs, f, comp)


if __name__ == "__main__":
    gen(Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]) if len(sys.argv) > 4 else 1)
