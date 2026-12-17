"""Copia os bancos SQLite (datasus.db e vacinacao.db) para o Postgres do Supabase.

Uso, na raiz do projeto, com o ambiente virtual ativado:

    python -m scripts.migrar_supabase            # copia tabelas que ainda nao existem
    python -m scripts.migrar_supabase --recriar  # apaga e recria as tabelas no Supabase

A conexao vem do arquivo .env (DB_USERNAME, DB_PASSWORD, DB_HOST, DB_PORT, DB_NAME)
ou, se existir, da variavel DATABASE_URL.
"""
import argparse
import os
import sys
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy import Double, MetaData, REAL, create_engine, inspect, text
from sqlalchemy.pool import NullPool

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
BANCOS = ["datasus.db", "vacinacao.db"]
LOTE = 5000

# Os paineis de vacinacao usam YEAR() e MONTH() (sintaxe MySQL). dt_vacina e
# texto ISO "AAAA-MM-DD", entao estas funcoes mantem as consultas inalteradas.
FUNCOES = [
    "CREATE OR REPLACE FUNCTION year(d text) RETURNS integer "
    "LANGUAGE sql IMMUTABLE AS $$ SELECT substr(d, 1, 4)::integer $$",
    "CREATE OR REPLACE FUNCTION month(d text) RETURNS integer "
    "LANGUAGE sql IMMUTABLE AS $$ SELECT substr(d, 6, 2)::integer $$",
]


def url_destino():
    url = os.getenv("DATABASE_URL")
    if url:
        return url
    obrigatorias = ["DB_USERNAME", "DB_PASSWORD", "DB_HOST", "DB_PORT", "DB_NAME"]
    faltando = [v for v in obrigatorias if not os.getenv(v)]
    if faltando:
        sys.exit(f"Variaveis ausentes no .env: {', '.join(faltando)}")
    usuario, senha, host, porta, nome = (os.getenv(v) for v in obrigatorias)
    return f"postgresql+psycopg2://{usuario}:{quote_plus(senha)}@{host}:{porta}/{nome}"


def copiar_tabela(origem, destino, tabela, recriar):
    nome = tabela.name
    if inspect(destino).has_table(nome):
        if not recriar:
            print(f"  - {nome}: ja existe no destino, ignorada (use --recriar)")
            return
        tabela.drop(destino)

    # REAL do SQLite vira DOUBLE PRECISION (REAL do Postgres tem so 6 digitos).
    for coluna in tabela.columns:
        if isinstance(coluna.type, REAL):
            coluna.type = Double()
    tabela.create(destino)

    total = 0
    with origem.connect().execution_options(stream_results=True) as src:
        resultado = src.execute(tabela.select()).mappings()
        while True:
            lote = resultado.fetchmany(LOTE)
            if not lote:
                break
            with destino.begin() as dst:
                dst.execute(tabela.insert(), [dict(linha) for linha in lote])
            total += len(lote)
            print(f"  - {nome}: {total} linhas", end="\r", flush=True)
    print(f"  - {nome}: {total} linhas copiadas      ")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--recriar", action="store_true",
                        help="apaga e recria as tabelas que ja existem no Supabase")
    args = parser.parse_args()

    load_dotenv(os.path.join(BASE_DIR, ".env"))
    destino = create_engine(url_destino(), poolclass=NullPool)
    with destino.connect() as conn:
        conn.execute(text("SELECT 1"))
    print("Conexao com o destino OK.")

    tabelas_copiadas = []
    for arquivo in BANCOS:
        caminho = os.path.join(DATA_DIR, arquivo)
        if not os.path.exists(caminho):
            sys.exit(f"{caminho} nao existe. Gere-o antes (python run.py ou "
                     f"python -m scripts.importar_json / importar_vacinacao).")
        print(f"\n{arquivo}")
        origem = create_engine(f"sqlite:///{caminho}", poolclass=NullPool)
        meta = MetaData()
        meta.reflect(bind=origem)
        for tabela in meta.sorted_tables:
            copiar_tabela(origem, destino, tabela, args.recriar)
            tabelas_copiadas.append(tabela.name)

    with destino.begin() as conn:
        if destino.dialect.name == "postgresql":
            for sql in FUNCOES:
                conn.execute(text(sql))
            # O app conecta como dono (postgres), que ignora RLS. Ativar RLS sem
            # politicas impede acesso pela Data API publica (chave anon).
            for nome in tabelas_copiadas:
                conn.execute(text(f'ALTER TABLE "{nome}" ENABLE ROW LEVEL SECURITY'))
    print("\nConcluido.")


if __name__ == "__main__":
    main()