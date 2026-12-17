import json
import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "datasus.db")


TABELAS = {
    "casos_humanos": {
        "json": "fa_casoshumanos_1994-2026.json",
        "colunas": [
            ("ID", "INTEGER PRIMARY KEY"),
            ("COD_UF_LPI", "INTEGER"),
            ("UF_LPI", "TEXT"),
            ("MACRORREG_LPI", "TEXT"),
            ("COD_MUN_LPI", "INTEGER"),
            ("MUN_LPI", "TEXT"),
            ("SEXO", "TEXT"),
            ("IDADE", "REAL"),
            ("DT_IS", "TEXT"),
            ("ANO_IS", "INTEGER"),
            ("MES_IS", "INTEGER"),
            ("SE_IS", "INTEGER"),
            ("MONITORAMENTO_IS", "TEXT"),
            ("OBITO", "TEXT"),
            ("DT_OBITO", "TEXT"),
        ],
        "colunas_uf": ["UF_LPI"],
        "indices": ["ANO_IS", "UF_LPI", "OBITO"],
    },
    "epizootias_pnh": {
        "json": "fa_epizpnh_1994-2026.json",
        "colunas": [
            ("ID", "INTEGER PRIMARY KEY"),
            ("COD_UF_OCOR", "INTEGER"),
            ("UF_OCOR", "TEXT"),
            ("MACRORREG_OCOR", "TEXT"),
            ("COD_MUN_OCOR", "INTEGER"),
            ("MUN_OCOR", "TEXT"),
            ("DATA_OCOR", "TEXT"),
            ("ANO_OCOR", "INTEGER"),
            ("MES_OCOR", "INTEGER"),
            ("SE_OCOR", "INTEGER"),
            ("MONITORAMENTO_OCOR", "TEXT"),
        ],
        "colunas_uf": ["UF_OCOR"],
        "indices": ["ANO_OCOR", "UF_OCOR"],
    },
}


def _limpar_valor(valor):
    if isinstance(valor, str):
        valor = valor.strip()
        return valor or None
    return valor


def _preparar_registros(nome_tabela, config):
    """Lê o JSON e devolve a lista de tuplas prontas para inserção."""
    caminho = os.path.join(DATA_DIR, config["json"])
    with open(caminho, "r", encoding="utf-8") as arquivo:
        registros = json.load(arquivo)["data"]

    nomes = [nome for nome, _ in config["colunas"]]
    linhas = []
    descartadas = 0
    for registro in registros:
        if registro.get("ID") is None:  # linha totalmente vazia
            descartadas += 1
            continue
        linha = {nome: _limpar_valor(registro.get(nome)) for nome in nomes}
        for coluna_uf in config["colunas_uf"]:
            if linha[coluna_uf]:
                linha[coluna_uf] = linha[coluna_uf].upper()
        linhas.append(tuple(linha[nome] for nome in nomes))

    print(f"  {nome_tabela}: {len(linhas)} registros importados"
          f" ({descartadas} linha(s) vazia(s) descartada(s))")
    return linhas


def importar(db_path=DB_PATH):
    """Recria o banco a partir dos JSONs. Grava em arquivo temporário e troca
    no final, para que quem estiver lendo o banco nunca veja um estado parcial."""
    temporario = db_path + ".tmp"
    if os.path.exists(temporario):
        os.remove(temporario)

    print(f"Importando JSON -> {db_path}")
    conexao = sqlite3.connect(temporario)
    try:
        with conexao:  # uma única transação
            for nome_tabela, config in TABELAS.items():
                definicao = ", ".join(f"{nome} {tipo}" for nome, tipo in config["colunas"])
                conexao.execute(f"CREATE TABLE {nome_tabela} ({definicao})")

                marcadores = ", ".join("?" for _ in config["colunas"])
                conexao.executemany(
                    f"INSERT INTO {nome_tabela} VALUES ({marcadores})",
                    _preparar_registros(nome_tabela, config),
                )

                for coluna in config["indices"]:
                    conexao.execute(
                        f"CREATE INDEX idx_{nome_tabela}_{coluna.lower()} "
                        f"ON {nome_tabela} ({coluna})"
                    )
    except Exception:
        conexao.close()
        os.remove(temporario)
        raise
    conexao.close()

    os.replace(temporario, db_path)
    print("Concluído.")


def banco_desatualizado(db_path=DB_PATH):
    """True se o banco não existe ou se algum JSON é mais novo que ele."""
    if not os.path.exists(db_path):
        return True
    data_db = os.path.getmtime(db_path)
    return any(
        os.path.getmtime(os.path.join(DATA_DIR, config["json"])) > data_db
        for config in TABELAS.values()
    )


def garantir_banco(db_path=DB_PATH):
    if banco_desatualizado(db_path):
        importar(db_path)
        return True
    return False


if __name__ == "__main__":
    importar()
