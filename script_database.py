import os
from collections import defaultdict
from pathlib import Path

import pandas as pd
import pymysql

pasta = Path(__file__).resolve().parent
arq_csv = pasta / "consolidado_febre_amarela.csv"

DB = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", 3306)),
    "user": os.getenv("DB_USER", "root"),
    "password": os.getenv("DB_PASSWORD", "labinfo"),
    "database": os.getenv("DB_NAME", "vacinacao_datasus"),
    "charset": "utf8mb4",
}

TAMANHO_BLOCO = 100000

COLUNAS = [
    "co_paciente",
    "tp_sexo_paciente",
    "sg_uf_estabelecimento",
    "co_vacina_grupo_atendimento",
    "co_estrategia_vacinacao",
    "dt_vacina",
]

TABELAS = [
    "vacinacao_febre_amarela",
    "doses_sexo_estado",
    "doses_grupo_estrategia",
    "doses_data",
    "sexo",
    "estado",
    "grupo",
    "estrategia",
]

# Descrição das regras aplicadas em cada coluna (usada no resumo final)
REGRAS = {
    "co_paciente": "Texto. Espaços das pontas removidos. Vazio -> NULL.",
    "tp_sexo_paciente": "Texto de 1 caractere, em maiúsculo. Vazio -> NULL. "
                        "Texto maior que 1 caractere é cortado.",
    "sg_uf_estabelecimento": "Texto de 2 caracteres, em maiúsculo. Vazio -> NULL. "
                             "Texto maior que 2 caracteres é cortado.",
    "co_vacina_grupo_atendimento": "Inteiro não negativo. Vazio, não numérico, "
                                   "negativo ou decimal -> NULL.",
    "co_estrategia_vacinacao": "Inteiro não negativo. Vazio, não numérico, "
                               "negativo ou decimal -> NULL.",
    "dt_vacina": "Data. Vazio ou data não reconhecida -> NULL.",
}

# Motivos que resultam em NULL
MOTIVOS_NULL = {
    "vazio": "vazio ou só espaços",
    "nao_numerico": "valor que não é número",
    "negativo": "número negativo",
    "decimal": "número decimal (não inteiro)",
    "data_invalida": "data não reconhecida",
}
# Ajustes em que o valor é mantido (não vira NULL)
MOTIVOS_AJUSTE = {
    "truncado": "texto maior que o limite da coluna, cortado (valor mantido)",
}


def fmt(n):
    return f"{n:,}".replace(",", ".")


def pct(parte, total):
    return f"{(parte / total * 100):.2f}%" if total else "0,00%"


def texto(serie, tamanho=None, maiusculo=False):
    s = serie.astype("string").str.strip()
    vazio = s.isna() | s.fillna("").eq("")
    contagem = {"vazio": int(vazio.sum())}

    if tamanho:
        contagem["truncado"] = int((s.str.len() > tamanho).fillna(False).sum())
    if maiusculo:
        s = s.str.upper()
    if tamanho:
        s = s.str[:tamanho]
    return s.mask(vazio, pd.NA), contagem


def inteiro(serie):
    bruto = serie.astype("string").str.strip()
    vazio = bruto.isna() | bruto.fillna("").eq("")

    n = pd.to_numeric(serie, errors="coerce")
    nao_numerico = n.isna() & ~vazio
    negativo = n < 0
    decimal = n.notna() & ~negativo & (n % 1 != 0)

    contagem = {
        "vazio": int(vazio.sum()),
        "nao_numerico": int(nao_numerico.sum()),
        "negativo": int(negativo.sum()),
        "decimal": int(decimal.sum()),
    }
    return n.mask(negativo | decimal).astype("Int64"), contagem


def data(serie):
    bruto = serie.astype("string").str.strip()
    vazio = bruto.isna() | bruto.fillna("").eq("")

    d = pd.to_datetime(serie, errors="coerce")
    invalida = d.isna() & ~vazio

    contagem = {"vazio": int(vazio.sum()), "data_invalida": int(invalida.sum())}
    return d.dt.date, contagem


def limpar(df):
    df = df.copy()
    stats = {}

    df["co_paciente"], stats["co_paciente"] = texto(df["co_paciente"])
    df["tp_sexo_paciente"], stats["tp_sexo_paciente"] = texto(df["tp_sexo_paciente"], 1, True)
    df["sg_uf_estabelecimento"], stats["sg_uf_estabelecimento"] = texto(df["sg_uf_estabelecimento"], 2, True)
    df["co_vacina_grupo_atendimento"], stats["co_vacina_grupo_atendimento"] = inteiro(df["co_vacina_grupo_atendimento"])
    df["co_estrategia_vacinacao"], stats["co_estrategia_vacinacao"] = inteiro(df["co_estrategia_vacinacao"])
    df["dt_vacina"], stats["dt_vacina"] = data(df["dt_vacina"])

    df = df[COLUNAS]
    nulos = {c: int(df[c].isna().sum()) for c in COLUNAS}

    vazias = df.isna().all(axis=1)
    descartadas = int(vazias.sum())
    df = df[~vazias]

    return df, descartadas, stats, nulos


def inserir_dimensoes(cur, df):
    def unicos(col, conv=lambda x: x):
        return [(conv(v),) for v in df[col].dropna().unique()]

    cur.executemany("INSERT IGNORE INTO sexo (tp_sexo_paciente) VALUES (%s)",
                    unicos("tp_sexo_paciente"))
    cur.executemany("INSERT IGNORE INTO estado (sg_uf_estabelecimento) VALUES (%s)",
                    unicos("sg_uf_estabelecimento"))
    cur.executemany("INSERT IGNORE INTO grupo (co_vacina_grupo_atendimento) VALUES (%s)",
                    unicos("co_vacina_grupo_atendimento", int))
    cur.executemany("INSERT IGNORE INTO estrategia (co_estrategia_vacinacao) VALUES (%s)",
                    unicos("co_estrategia_vacinacao", int))


def nulo(v):
    return None if pd.isna(v) else v


def inteiro_ou_none(v):
    return None if pd.isna(v) else int(v)


def inserir_fatos(cur, df, proximo_id):
    ids = range(proximo_id, proximo_id + len(df))
    linhas = list(zip(
        ids,
        map(nulo, df["co_paciente"]),
        map(nulo, df["tp_sexo_paciente"]),
        map(nulo, df["sg_uf_estabelecimento"]),
        map(inteiro_ou_none, df["co_vacina_grupo_atendimento"]),
        map(inteiro_ou_none, df["co_estrategia_vacinacao"]),
        map(nulo, df["dt_vacina"]),
    ))

    cur.executemany(
        "INSERT INTO vacinacao_febre_amarela (id, co_paciente, qtd_doses) VALUES (%s, %s, 1)",
        [(i, pac) for i, pac, *_ in linhas],
    )
    cur.executemany(
        "INSERT INTO doses_sexo_estado (vacinacao_id, tp_sexo_paciente, sg_uf_estabelecimento) "
        "VALUES (%s, %s, %s)",
        [(i, sx, uf) for i, _, sx, uf, *_ in linhas],
    )
    cur.executemany(
        "INSERT INTO doses_grupo_estrategia (vacinacao_id, co_vacina_grupo_atendimento, co_estrategia_vacinacao) "
        "VALUES (%s, %s, %s)",
        [(i, g, e) for i, _, _, _, g, e, _ in linhas],
    )
    cur.executemany(
        "INSERT INTO doses_data (vacinacao_id, dt_vacina) VALUES (%s, %s)",
        [(i, dt) for i, *_, dt in linhas],
    )
    return proximo_id + len(df)


def imprimir_resumo(lidos, inseridos, descartados, stats, nulos, contagem_tabelas):
    linha = "=" * 70
    print(f"\n{linha}")
    print("RESUMO DO TRATAMENTO DE DADOS")
    print(linha)

    print("\n[1] VISÃO GERAL")
    print(f"  Linhas lidas do CSV : {fmt(lidos)}")
    print(f"  Registros inseridos : {fmt(inseridos)} ({pct(inseridos, lidos)})")
    print(f"  Linhas descartadas  : {fmt(descartados)} ({pct(descartados, lidos)})")
    print("    Condição de descarte: as 6 colunas da linha estão vazias/inválidas.")
    print("    Qualquer linha com pelo menos 1 coluna aproveitável é mantida.")

    print("\n[2] TRATAMENTO POR COLUNA")
    print("  (percentuais calculados sobre as linhas lidas)")
    for c in COLUNAS:
        total_null = nulos[c]
        validos = lidos - total_null
        print(f"\n  {c}")
        print(f"    Regra   : {REGRAS[c]}")
        print(f"    Válidos : {fmt(validos)} ({pct(validos, lidos)})")
        print(f"    NULL    : {fmt(total_null)} ({pct(total_null, lidos)})")
        for chave, descricao in MOTIVOS_NULL.items():
            if chave in stats[c]:
                n = stats[c][chave]
                print(f"      - {descricao}: {fmt(n)}")
        for chave, descricao in MOTIVOS_AJUSTE.items():
            if chave in stats[c]:
                n = stats[c][chave]
                print(f"    Ajustados: {fmt(n)} ({descricao})")

    print("\n[3] REGISTROS NO BANCO (total atual em cada tabela)")
    for t in TABELAS:
        print(f"  {t:28s} {fmt(contagem_tabelas[t])}")

    print("\n[4] OBSERVAÇÕES")
    print("  - Valores inválidos foram gravados como NULL; o registro foi mantido.")
    print("  - Para achar os inválidos no banco use, por exemplo:")
    print("      SELECT COUNT(*) FROM doses_data WHERE dt_vacina IS NULL;")
    print("  - As linhas descartadas estão contadas como 'vazio' em cada coluna.")
    print(linha)


def main():
    if not arq_csv.exists():
        raise SystemExit(f"CSV não encontrado: {arq_csv}\nRode antes o filtros-vacinas.py")

    conn = pymysql.connect(**DB)
    total_lidos = total_inseridos = total_descartados = 0
    total_stats = {c: defaultdict(int) for c in COLUNAS}
    total_nulos = {c: 0 for c in COLUNAS}
    contagem_tabelas = {}

    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM vacinacao_febre_amarela")
            proximo_id = cur.fetchone()[0]

        for bloco in pd.read_csv(arq_csv, chunksize=TAMANHO_BLOCO, dtype=str):
            total_lidos += len(bloco)
            bloco, descartadas, stats, nulos = limpar(bloco)
            total_descartados += descartadas
            for c in COLUNAS:
                total_nulos[c] += nulos[c]
                for motivo, n in stats[c].items():
                    total_stats[c][motivo] += n

            if bloco.empty:
                continue

            try:
                with conn.cursor() as cur:
                    inserir_dimensoes(cur, bloco)
                    proximo_id = inserir_fatos(cur, bloco, proximo_id)
                conn.commit()  # um commit por bloco
            except Exception:
                conn.rollback()
                raise

            total_inseridos += len(bloco)
            print(f"{fmt(total_inseridos)} registros inseridos...", flush=True)

        with conn.cursor() as cur:
            for t in TABELAS:
                cur.execute(f"SELECT COUNT(*) FROM {t}")
                contagem_tabelas[t] = cur.fetchone()[0]
    finally:
        conn.close()

    imprimir_resumo(total_lidos, total_inseridos, total_descartados,
                    total_stats, total_nulos, contagem_tabelas)


if __name__ == "__main__":
    main()