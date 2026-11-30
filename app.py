import os
import json
import shutil
import sqlite3
import traceback
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Optional
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
STATIC_DIR = os.path.join(BASE_DIR, "static")
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(STATIC_DIR, exist_ok=True)
os.makedirs(TEMPLATES_DIR, exist_ok=True)

app = FastAPI(title="CPFL Energia | Gestão de Visitas e Contratadas")
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

DB_NAME = os.path.join(BASE_DIR, "database.db")


@app.exception_handler(Exception)
async def debug_exception_handler(request: Request, exc: Exception):
    return PlainTextResponse(traceback.format_exc(), status_code=500)


def get_db():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS localidades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            empresa_contratada TEXT NOT NULL,
            uf TEXT NOT NULL DEFAULT 'SP',
            cidade TEXT NOT NULL,
            regiao TEXT NOT NULL,
            latitude REAL NOT NULL,
            longitude REAL NOT NULL
        )
    """)

    # Migração automática caso o banco anterior tenha sido criado sem a coluna 'uf'
    colunas = [r[1] for r in cursor.execute("PRAGMA table_info(localidades)").fetchall()]
    if "uf" not in colunas:
        cursor.execute("ALTER TABLE localidades ADD COLUMN uf TEXT DEFAULT 'SP'")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS colaboradores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            cargo TEXT,
            matricula TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS perguntas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            categoria TEXT NOT NULL,
            texto TEXT NOT NULL,
            peso REAL NOT NULL DEFAULT 1.0,
            ativa INTEGER DEFAULT 1
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS avaliacoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tipo_pesquisa TEXT NOT NULL, -- 'SGI', 'Visita', 'CSC Itinerante'
            localidade_id INTEGER NOT NULL,
            colaborador_id INTEGER NOT NULL,
            data_visita TEXT NOT NULL,
            status TEXT DEFAULT 'Concluída', -- 'Planejada' ou 'Concluída'
            pontuacao_final REAL DEFAULT 0.0,
            observacoes_gerais TEXT,
            FOREIGN KEY(localidade_id) REFERENCES localidades(id),
            FOREIGN KEY(colaborador_id) REFERENCES colaboradores(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS respostas_avaliacao (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            avaliacao_id INTEGER NOT NULL,
            pergunta_id INTEGER NOT NULL,
            status_resposta TEXT NOT NULL, -- 'Atende', 'Atende Parcial', 'Não Atende'
            nota_obtida REAL NOT NULL,
            peso_aplicado REAL NOT NULL,
            comentario TEXT,
            foto1 TEXT,
            foto2 TEXT,
            FOREIGN KEY(avaliacao_id) REFERENCES avaliacoes(id),
            FOREIGN KEY(pergunta_id) REFERENCES perguntas(id)
        )
    """)

    # Popula perguntas iniciais padrão caso o banco esteja vazio
    qtd_perguntas = cursor.execute("SELECT COUNT(*) FROM perguntas").fetchone()[0]
    if qtd_perguntas == 0:
        perguntas_padrao = [
            ("Segurança / SGI", "Equipe utiliza EPIs completos, higienizados e dentro da validade (CA)?", 3.0),
            ("Segurança / SGI", "Análise Preliminar de Risco (APR) preenchida, assinada e condizente com a atividade?", 3.0),
            ("Frota & Ferramental", "Veículos e equipamentos possuem checklist diário e aterramento temporário validado?", 2.0),
            ("Atendimento & CSC", "Uniformização, postura operacional e organização da base atendem ao padrão CPFL?", 2.0),
        ]
        cursor.executemany(
            "INSERT INTO perguntas (categoria, texto, peso) VALUES (?, ?, ?)",
            perguntas_padrao
        )

    conn.commit()
    conn.close()


init_db()


def obter_coordenadas_municipio(cidade: str, uf: str):
    """Consulta latitude/longitude oficial do município em SP ou RS via Nominatim."""
    try:
        query = urllib.parse.quote(f"{cidade}, {uf}, Brasil")
        url = f"https://nominatim.openstreetmap.org/search?q={query}&format=json&limit=1"
        req = urllib.request.Request(url, headers={"User-Agent": "CPFL-Gestao-Contratadas/1.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
            if dados:
                return float(dados[0]["lat"]), float(dados[0]["lon"])
    except Exception:
        pass
    # Fallback para coordenadas centrais do estado caso esteja offline
    return (-22.9056, -47.0608) if uf == "SP" else (-30.0346, -51.2177)


@app.get("/", response_class=HTMLResponse)
async def home():
    caminho_html = os.path.join(TEMPLATES_DIR, "index.html")
    with open(caminho_html, "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


# --- API DE DADOS CONSOLIDADOS ---
@app.get("/api/dados-gerais")
def dados_gerais(
    uf: str = "TODOS",
    cidade: str = "TODAS",
    tipo_pesquisa: str = "TODOS",
    data_inicio: str = "2000-01-01",
    data_fim: str = "2099-12-31"
):
    conn = get_db()

    localidades = [dict(r) for r in conn.execute("SELECT * FROM localidades ORDER BY uf, cidade, regiao").fetchall()]
    colaboradores = [dict(r) for r in conn.execute("SELECT * FROM colaboradores ORDER BY nome").fetchall()]
    perguntas = [dict(r) for r in conn.execute("SELECT * FROM perguntas WHERE ativa = 1 ORDER BY categoria, id").fetchall()]

    query_aval = """
        SELECT a.*, l.empresa_contratada, l.uf, l.cidade, l.regiao, l.latitude, l.longitude,
               c.nome as colaborador_nome, c.cargo as colaborador_cargo, c.matricula as colaborador_matricula
        FROM avaliacoes a
        JOIN localidades l ON a.localidade_id = l.id
        JOIN colaboradores c ON a.colaborador_id = c.id
        WHERE a.data_visita BETWEEN ? AND ?
    """
    params = [data_inicio, data_fim]

    if uf != "TODOS":
        query_aval += " AND l.uf = ?"
        params.append(uf)
    if cidade != "TODAS":
        query_aval += " AND l.cidade = ?"
        params.append(cidade)
    if tipo_pesquisa != "TODOS":
        query_aval += " AND a.tipo_pesquisa = ?"
        params.append(tipo_pesquisa)

    query_aval += " ORDER BY a.data_visita DESC, a.id DESC"
    avaliacoes = [dict(r) for r in conn.execute(query_aval, params).fetchall()]

    resumo_localidades = []
    for loc in localidades:
        if uf != "TODOS" and loc["uf"] != uf:
            continue
        if cidade != "TODAS" and loc["cidade"] != cidade:
            continue

        avals_loc = [a for a in avaliacoes if a["localidade_id"] == loc["id"]]
        concluidas = [a for a in avals_loc if a["status"] == "Concluída"]
        media_ader = round(sum(a["pontuacao_final"] for a in concluidas) / len(concluidas), 1) if concluidas else 0.0

        resumo_localidades.append({
            **loc,
            "planejadas": len(avals_loc),
            "realizadas": len(concluidas),
            "aderencia": media_ader
        })

    cidades_cadastradas = sorted(list({l["cidade"] for l in localidades if uf == "TODOS" or l["uf"] == uf}))

    conn.close()
    return {
        "localidades": localidades,
        "resumo_localidades": resumo_localidades,
        "colaboradores": colaboradores,
        "perguntas": perguntas,
        "avaliacoes": avaliacoes,
        "cidades_cadastradas": cidades_cadastradas
    }


# --- CADASTROS ---
@app.post("/api/localidades")
def cadastrar_localidade(
    empresa_contratada: str = Form(...),
    uf: str = Form(...),
    cidade: str = Form(...),
    regiao: str = Form(...)
):
    conn = get_db()
    base_lat, base_lng = obter_coordenadas_municipio(cidade, uf)
    qtd_mesma_cidade = conn.execute(
        "SELECT COUNT(*) FROM localidades WHERE cidade = ? AND uf = ?",
        (cidade, uf)
    ).fetchone()[0]

    # Deslocamento leve (~1,5 km) caso haja mais de uma base na mesma cidade para não sobrepor pinos
    lat_final = round(base_lat + (qtd_mesma_cidade * 0.014), 5)
    lng_final = round(base_lng - (qtd_mesma_cidade * 0.014), 5)

    conn.execute(
        "INSERT INTO localidades (empresa_contratada, uf, cidade, regiao, latitude, longitude) VALUES (?, ?, ?, ?, ?, ?)",
        (empresa_contratada, uf, cidade, regiao, lat_final, lng_final)
    )
    conn.commit()
    conn.close()
    return {"status": "ok"}


@app.post("/api/colaboradores")
def cadastrar_colaborador(nome: str = Form(...), cargo: str = Form(""), matricula: str = Form("")):
    conn = get_db()
    conn.execute("INSERT INTO colaboradores (nome, cargo, matricula) VALUES (?, ?, ?)", (nome, cargo, matricula))
    conn.commit()
    conn.close()
    return {"status": "ok"}


@app.post("/api/perguntas")
def cadastrar_pergunta(categoria: str = Form(...), texto: str = Form(...), peso: float = Form(...)):
    conn = get_db()
    conn.execute("INSERT INTO perguntas (categoria, texto, peso, ativa) VALUES (?, ?, ?, 1)", (categoria, texto, peso))
    conn.commit()
    conn.close()
    return {"status": "ok"}


@app.put("/api/perguntas/{pergunta_id}/peso")
def atualizar_peso_pergunta(pergunta_id: int, peso: float = Form(...)):
    conn = get_db()
    conn.execute("UPDATE perguntas SET peso = ? WHERE id = ?", (peso, pergunta_id))
    conn.commit()
    conn.close()
    return {"status": "ok"}


@app.delete("/api/perguntas/{pergunta_id}")
def excluir_pergunta(pergunta_id: int):
    conn = get_db()
    conn.execute("UPDATE perguntas SET ativa = 0 WHERE id = ?", (pergunta_id,))
    conn.commit()
    conn.close()
    return {"status": "ok"}


# --- AGENDAMENTO E SUBMISSÃO DE AVALIAÇÃO ---
@app.post("/api/avaliacoes/agendar")
def agendar_visita(
    tipo_pesquisa: str = Form(...),
    localidade_id: int = Form(...),
    colaborador_id: int = Form(...),
    data_visita: str = Form(...)
):
    conn = get_db()
    conn.execute(
        """INSERT INTO avaliacoes (tipo_pesquisa, localidade_id, colaborador_id, data_visita, status)
           VALUES (?, ?, ?, ?, 'Planejada')""",
        (tipo_pesquisa, localidade_id, colaborador_id, data_visita)
    )
    conn.commit()
    conn.close()
    return {"status": "ok"}


@app.post("/api/avaliacoes/registrar")
async def registrar_avaliacao(request: Request):
    form = await request.form()
    conn = get_db()

    avaliacao_id = form.get("avaliacao_id")
    tipo_pesquisa = form.get("tipo_pesquisa")
    localidade_id = int(form.get("localidade_id"))
    colaborador_id = int(form.get("colaborador_id"))
    data_visita = form.get("data_visita")
    obs_gerais = form.get("observacoes_gerais", "")

    if avaliacao_id and avaliacao_id != "NOVA":
        av_id = int(avaliacao_id)
        conn.execute("DELETE FROM respostas_avaliacao WHERE avaliacao_id = ?", (av_id,))
    else:
        cursor = conn.execute(
            """INSERT INTO avaliacoes (tipo_pesquisa, localidade_id, colaborador_id, data_visita, status)
               VALUES (?, ?, ?, ?, 'Concluída')""",
            (tipo_pesquisa, localidade_id, colaborador_id, data_visita)
        )
        av_id = cursor.lastrowid

    perguntas = conn.execute("SELECT * FROM perguntas WHERE ativa = 1").fetchall()
    peso_total = 0.0
    pontos_obtidos = 0.0

    for p in perguntas:
        pid = p["id"]
        peso = float(p["peso"])
        status_resp = form.get(f"status_{pid}")
        if not status_resp:
            continue

        comentario = form.get(f"comentario_{pid}", "")
        mult = 1.0 if status_resp == "Atende" else (0.5 if status_resp == "Atende Parcial" else 0.0)
        nota = peso * mult
        peso_total += peso
        pontos_obtidos += nota

        fotos_salvas = [None, None]
        for idx in [1, 2]:
            arquivo = form.get(f"foto{idx}_{pid}")
            if arquivo and hasattr(arquivo, "filename") and arquivo.filename:
                ext = os.path.splitext(arquivo.filename)[1] or ".jpg"
                nome_arq = f"av_{av_id}_p{pid}_f{idx}_{int(datetime.now().timestamp())}{ext}"
                caminho = os.path.join(UPLOAD_DIR, nome_arq)
                with open(caminho, "wb") as f_out:
                    shutil.copyfileobj(arquivo.file, f_out)
                fotos_salvas[idx - 1] = f"/uploads/{nome_arq}"

        conn.execute("""
            INSERT INTO respostas_avaliacao
            (avaliacao_id, pergunta_id, status_resposta, nota_obtida, peso_aplicado, comentario, foto1, foto2)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (av_id, pid, status_resp, nota, peso, comentario, fotos_salvas[0], fotos_salvas[1]))

    pontuacao_final = round((pontos_obtidos / peso_total) * 100, 1) if peso_total > 0 else 0.0

    conn.execute("""
        UPDATE avaliacoes
        SET status = 'Concluída', pontuacao_final = ?, observacoes_gerais = ?,
            tipo_pesquisa = ?, localidade_id = ?, colaborador_id = ?, data_visita = ?
        WHERE id = ?
    """, (pontuacao_final, obs_gerais, tipo_pesquisa, localidade_id, colaborador_id, data_visita, av_id))

    conn.commit()
    conn.close()
    return {"status": "ok", "avaliacao_id": av_id, "pontuacao_final": pontuacao_final}


@app.get("/api/avaliacoes/{avaliacao_id}/relatorio")
def obter_relatorio(avaliacao_id: int):
    conn = get_db()
    avaliacao = dict(conn.execute("""
        SELECT a.*, l.empresa_contratada, l.uf, l.cidade, l.regiao,
               c.nome as colaborador_nome, c.cargo as colaborador_cargo, c.matricula as colaborador_matricula
        FROM avaliacoes a
        JOIN localidades l ON a.localidade_id = l.id
        JOIN colaboradores c ON a.colaborador_id = c.id
        WHERE a.id = ?
    """, (avaliacao_id,)).fetchone())

    itens = [dict(r) for r in conn.execute("""
        SELECT r.*, p.categoria, p.texto,
               ROUND((r.nota_obtida / r.peso_aplicado) * 100, 1) as percentual
        FROM respostas_avaliacao r
        JOIN perguntas p ON r.pergunta_id = p.id
        WHERE r.avaliacao_id = ?
        ORDER BY p.categoria, p.id
    """, (avaliacao_id,)).fetchall()]

    historico_localidade = [dict(r) for r in conn.execute("""
        SELECT id, data_visita, tipo_pesquisa, pontuacao_final
        FROM avaliacoes
        WHERE localidade_id = ? AND status = 'Concluída'
        ORDER BY data_visita ASC, id ASC
    """, (avaliacao["localidade_id"],)).fetchall()]

    conn.close()
    return {
        "avaliacao": avaliacao,
        "itens": itens,
        "historico": historico_localidade
    }