import csv
import os
import sys
import time
from datetime import date
from pathlib import Path

import pymysql

pasta = Path(__file__).resolve().parent
ARQ_CSV = pasta / "resumo_supabase.csv"

ORIGEM = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", 3306)),
    "user": os.getenv("DB_USER", "root"),
    "password": os.getenv("DB_PASSWORD", "labinfo"),
    "database": os.getenv("DB_NAME", "vacinacao_datasus"),
    "charset": "utf8mb4",
}

DESTINO = {
    "host": os.getenv("DEST_HOST", ORIGEM["host"]),
    "port": int(os.getenv("DEST_PORT", ORIGEM["port"])),
    "user": os.getenv("DEST_USER", ORIGEM["user"]),
    "password": os.getenv("DEST_PASSWORD", ORIGEM["password"]),
    "database": os.getenv("DEST_NAME", "vacinacao_resumo"),
    "charset": "utf8mb4",
}

TAMANHO_INSERT = 1000

SQL_TABELAS = [
    """
    CREATE TABLE IF NOT EXISTS vacinacao_agregada (
        id                           INT UNSIGNED NOT NULL AUTO_INCREMENT,
        tp_sexo_paciente             CHAR(1)            NULL,
        sg_uf_estabelecimento        CHAR(2)            NULL,
        co_vacina_grupo_atendimento  MEDIUMINT UNSIGNED NULL,
        co_estrategia_vacinacao      MEDIUMINT UNSIGNED NULL,
        dt_vacina                    DATE               NULL,
        qtd_doses                    INT UNSIGNED   NOT NULL,
        PRIMARY KEY (id),
        KEY idx_data (dt_vacina)
    ) ENGINE=InnoDB
    """,
    # Uma linha por partição (mês) concluída. É gravada na MESMA transação
    # dos dados do mês, então ou entram os dois ou nenhum dos dois.
    """
    CREATE TABLE IF NOT EXISTS controle_progresso (
        particao      VARCHAR(10)     NOT NULL,
        grupos        INT UNSIGNED    NOT NULL,
        doses         BIGINT UNSIGNED NOT NULL,
        concluido_em  TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (particao)
    ) ENGINE=InnoDB
    """,
]

SQL_AGREGAR = """
    SELECT s.tp_sexo_paciente,
           s.sg_uf_estabelecimento,
           g.co_vacina_grupo_atendimento,
           g.co_estrategia_vacinacao,
           d.dt_vacina,
           COUNT(*) AS qtd
    FROM doses_data d
    JOIN doses_sexo_estado s     ON s.vacinacao_id = d.vacinacao_id
    JOIN doses_grupo_estrategia g ON g.vacinacao_id = d.vacinacao_id
    WHERE {filtro}
    GROUP BY s.tp_sexo_paciente, s.sg_uf_estabelecimento,
             g.co_vacina_grupo_atendimento, g.co_estrategia_vacinacao,
             d.dt_vacina
"""

SQL_INSERIR = """
    INSERT INTO vacinacao_agregada
        (tp_sexo_paciente, sg_uf_estabelecimento, co_vacina_grupo_atendimento,
         co_estrategia_vacinacao, dt_vacina, qtd_doses)
    VALUES (%s, %s, %s, %s, %s, %s)
"""


def fmt(n):
    return f"{int(n):,}".replace(",", ".")


def conectar(cfg, sem_banco=False, autocommit=False):
    cfg = dict(cfg)
    if sem_banco:
        cfg.pop("database")
    return pymysql.connect(**cfg, autocommit=autocommit)


def preparar_destino():
    conn = conectar(DESTINO, sem_banco=True, autocommit=True)
    with conn.cursor() as cur:
        cur.execute(
            f"CREATE DATABASE IF NOT EXISTS `{DESTINO['database']}` "
            "CHARACTER SET utf8mb4"
        )
    conn.close()

    conn = conectar(DESTINO, autocommit=True)
    with conn.cursor() as cur:
        for sql in SQL_TABELAS:
            cur.execute(sql)
    conn.close()


def meses(ini, fim):
    y, m = ini.year, ini.month
    while (y, m) <= (fim.year, fim.month):
        y2, m2 = (y + 1, 1) if m == 12 else (y, m + 1)
        yield f"{y:04d}-{m:02d}", date(y, m, 1), date(y2, m2, 1)
        y, m = y2, m2


def listar_particoes(origem):
    with origem.cursor() as cur:
        cur.execute("SELECT MIN(dt_vacina), MAX(dt_vacina) FROM doses_data")
        minimo, maximo = cur.fetchone()

    particoes = []
    if minimo and maximo:
        particoes.extend(meses(minimo, maximo))
    particoes.append(("sem_data", None, None))
    return particoes, minimo, maximo


def processar(origem, destino, nome, inicio, fim):
    if inicio is None:
        filtro, params = "d.dt_vacina IS NULL", ()
    else:
        filtro, params = "d.dt_vacina >= %s AND d.dt_vacina < %s", (inicio, fim)

    with origem.cursor() as cur:
        cur.execute(SQL_AGREGAR.format(filtro=filtro), params)
        linhas = cur.fetchall()

    doses = sum(l[5] for l in linhas)

    with destino.cursor() as cur:
        for i in range(0, len(linhas), TAMANHO_INSERT):
            cur.executemany(SQL_INSERIR, linhas[i:i + TAMANHO_INSERT])
        cur.execute(
            "INSERT INTO controle_progresso (particao, grupos, doses) VALUES (%s, %s, %s)",
            (nome, len(linhas), doses),
        )
    destino.commit()  # só aqui a partição passa a existir de verdade
    return len(linhas), doses


COLUNAS_AGREGADAS = [
    "tp_sexo_paciente",
    "sg_uf_estabelecimento",
    "co_vacina_grupo_atendimento",
    "co_estrategia_vacinacao",
    "dt_vacina",
]

REGRAS = {
    "tp_sexo_paciente": "Copiado da origem, sem alteração. NULL agrupa com NULL.",
    "sg_uf_estabelecimento": "Copiado da origem, sem alteração. NULL agrupa com NULL.",
    "co_vacina_grupo_atendimento": "Copiado da origem, sem alteração. NULL agrupa com NULL.",
    "co_estrategia_vacinacao": "Copiado da origem, sem alteração. NULL agrupa com NULL.",
    "dt_vacina": "Copiado da origem, sem alteração. NULL agrupa com NULL.",
}


def pct(parte, total):
    return f"{(parte / total * 100):.2f}%" if total else "0,00%"


def duracao(segundos):
    h, resto = divmod(int(segundos), 3600)
    m, s = divmod(resto, 60)
    return f"{h}h {m:02d}min {s:02d}s"


def imprimir_resumo(destino, origem, verificar, execucao):
    linha = "=" * 70

    # Uma única leitura do banco resumido calcula todas as estatísticas
    algum_nulo = " OR ".join(f"{c} IS NULL" for c in COLUNAS_AGREGADAS)
    partes = [
        "COUNT(*)",
        "COALESCE(SUM(qtd_doses), 0)",
        "COALESCE(MAX(qtd_doses), 0)",
        f"COALESCE(SUM(CASE WHEN {algum_nulo} THEN qtd_doses ELSE 0 END), 0)",
    ]
    for c in COLUNAS_AGREGADAS:
        partes.append(f"COUNT(DISTINCT {c})")
        partes.append(f"COALESCE(SUM(CASE WHEN {c} IS NULL THEN qtd_doses ELSE 0 END), 0)")
        partes.append(f"COALESCE(SUM({c} IS NULL), 0)")

    with destino.cursor() as cur:
        cur.execute("SELECT " + ", ".join(partes) + " FROM vacinacao_agregada")
        r = [int(v) for v in cur.fetchone()]
        cur.execute("SELECT COUNT(*) FROM controle_progresso")
        particoes_total = cur.fetchone()[0]
        cur.execute(
            "SELECT table_name, ROUND((data_length + index_length) / 1024 / 1024, 2) "
            "FROM information_schema.tables WHERE table_schema = %s",
            (DESTINO["database"],),
        )
        tamanhos = dict(cur.fetchall())

    linhas_total, doses_total, maior_grupo, doses_com_nulo = r[:4]
    por_coluna = {
        c: r[4 + 3 * i: 7 + 3 * i] for i, c in enumerate(COLUNAS_AGREGADAS)
    }

    print(f"\n{linha}\nRESUMO DO TRATAMENTO DE DADOS\n{linha}")

    print("\n[1] VISÃO GERAL")
    print(f"  Doses processadas (origem)  : {fmt(doses_total)}")
    print(f"  Linhas no banco resumido    : {fmt(linhas_total)}")
    if doses_total:
        reducao = (1 - linhas_total / doses_total) * 100
        print(f"  Redução no nº de linhas     : {reducao:.2f}%")
    if linhas_total:
        print(f"  Média de doses por linha    : {doses_total / linhas_total:.1f}")
    print(f"  Maior agrupamento           : {fmt(maior_grupo)} doses em uma única linha")

    print("\n[2] REGRA DE AGRUPAMENTO")
    print("  Condição: doses com valores IGUAIS nas 5 colunas abaixo viram 1 linha.")
    print("    " + ", ".join(COLUNAS_AGREGADAS))
    print("  O campo qtd_doses guarda quantas doses a linha representa.")
    print("  Nenhuma dose é perdida: use SUM(qtd_doses), e não COUNT(*), nos gráficos.")
    print("  O co_paciente não é copiado (é ele que ocupa a maior parte do espaço).")

    print("\n[3] TRATAMENTO POR COLUNA")
    print("  (percentuais calculados sobre o total de doses)")
    for c in COLUNAS_AGREGADAS:
        distintos, doses_nulas, linhas_nulas = por_coluna[c]
        print(f"\n  {c}")
        print(f"    Regra             : {REGRAS[c]}")
        print(f"    Valores distintos : {fmt(distintos)}")
        print(f"    Doses com NULL    : {fmt(doses_nulas)} ({pct(doses_nulas, doses_total)})")
        print(f"    Linhas com NULL   : {fmt(linhas_nulas)}")

    print("\n[4] QUALIDADE DOS DADOS")
    completas = doses_total - doses_com_nulo
    print(f"  Doses completas (nenhuma coluna NULL)   : {fmt(completas)} ({pct(completas, doses_total)})")
    print(f"  Doses com ao menos 1 coluna NULL        : {fmt(doses_com_nulo)} ({pct(doses_com_nulo, doses_total)})")
    print("  Os NULL vêm da carga original (valor vazio/inválido no CSV).")

    print("\n[5] EXECUÇÃO")
    print(f"  Partições (meses) concluídas no total   : {fmt(particoes_total)}")
    print(f"  Concluídas em execuções anteriores      : {fmt(execucao['anteriores'])}")
    print(f"  Processadas nesta execução              : {fmt(execucao['particoes'])}")
    print(f"  Doses processadas nesta execução        : {fmt(execucao['doses'])}")
    print(f"  Tempo desta execução                    : {duracao(time.time() - execucao['inicio'])}")

    print("\n[6] TAMANHO NO DESTINO (MB)")
    for tabela, mb in tamanhos.items():
        print(f"  {tabela:28s} {mb}")
    total_mb = sum(float(v) for v in tamanhos.values())
    print(f"  {'TOTAL':28s} {total_mb:.2f}   (limite do Supabase: 500)")

    if verificar:
        print("\n[7] CONFERÊNCIA COM A ORIGEM")
        print("  Contando doses na origem (pode demorar)...")
        with origem.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM doses_data")
            total_origem = cur.fetchone()[0]
        status = "OK" if total_origem == doses_total else "DIVERGENTE"
        print(f"  Doses na origem : {fmt(total_origem)}")
        print(f"  Doses no destino: {fmt(doses_total)}  -> {status}")

    print("\n[OBSERVAÇÕES]")
    print("  - Nenhum valor foi alterado: os dados foram apenas agrupados.")
    print("  - NULL é tratado como um valor: doses com NULL na mesma coluna se juntam.")
    print("  - Para achar os NULL: SELECT SUM(qtd_doses) FROM vacinacao_agregada")
    print("    WHERE dt_vacina IS NULL;")
    print(linha)


def exportar_csv():
    """Exporta o banco resumido para CSV (sem o id), pronto para importar no Supabase."""
    conn = conectar(DESTINO, autocommit=True)
    total = 0
    with conn.cursor(pymysql.cursors.SSCursor) as cur, \
            open(ARQ_CSV, "w", newline="", encoding="utf-8") as f:
        cur.execute(
            "SELECT tp_sexo_paciente, sg_uf_estabelecimento, co_vacina_grupo_atendimento, "
            "co_estrategia_vacinacao, dt_vacina, qtd_doses FROM vacinacao_agregada "
            "ORDER BY dt_vacina, sg_uf_estabelecimento"
        )
        w = csv.writer(f)
        w.writerow(["tp_sexo_paciente", "sg_uf_estabelecimento",
                    "co_vacina_grupo_atendimento", "co_estrategia_vacinacao",
                    "dt_vacina", "qtd_doses"])
        for linha in cur:
            w.writerow(["" if v is None else v for v in linha])  # vazio = NULL
            total += 1
    conn.close()
    print(f"{fmt(total)} linhas exportadas para: {ARQ_CSV}")
    print(f"Tamanho do arquivo: {ARQ_CSV.stat().st_size / 1024 / 1024:.1f} MB")


def main():
    if "--exportar" in sys.argv:
        exportar_csv()
        return

    verificar = "--verificar" in sys.argv
    execucao = {"inicio": time.time(), "particoes": 0, "doses": 0, "anteriores": 0}

    preparar_destino()
    origem = conectar(ORIGEM, autocommit=True)  # sem transação longa aberta
    destino = conectar(DESTINO)

    try:
        particoes, minimo, maximo = listar_particoes(origem)

        with destino.cursor() as cur:
            cur.execute("SELECT particao FROM controle_progresso")
            concluidas = {r[0] for r in cur.fetchall()}

        pendentes = [p for p in particoes if p[0] not in concluidas]
        execucao["anteriores"] = len(concluidas)
        print(f"Período na origem: {minimo} a {maximo}")
        print(f"Partições: {len(particoes)} no total, {len(concluidas)} já concluídas, "
              f"{len(pendentes)} a processar.")
        if concluidas:
            print("Retomando de onde parou (Ctrl+C interrompe com segurança).\n")

        for k, (nome, inicio, fim) in enumerate(pendentes, start=1):
            try:
                grupos, doses = processar(origem, destino, nome, inicio, fim)
            except BaseException:
                destino.rollback()  # descarta a partição incompleta
                raise
            execucao["particoes"] += 1
            execucao["doses"] += doses
            print(f"[{k}/{len(pendentes)}] {nome}: {fmt(doses)} doses -> {fmt(grupos)} linhas",
                  flush=True)

    except KeyboardInterrupt:
        print("\nInterrompido. Nada ficou pela metade: rode de novo para continuar.")
        origem.close()
        destino.close()
        sys.exit(130)

    imprimir_resumo(destino, origem, verificar, execucao)
    origem.close()
    destino.close()


if __name__ == "__main__":
    main()