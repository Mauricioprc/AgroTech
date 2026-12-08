import re
import unicodedata
from datetime import datetime

from flask import (
    Blueprint,
    Response,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from auth import login_required
from csrf import validate_csrf_or_abort
from db import get_db, obter_configuracao
from dinheiro import centavos_para_reais, string_para_centavos
from horario import agora, hoje
from pdf import gerar_pdf_orcamento, gerar_preview_png

bp = Blueprint("orcamentos", __name__, url_prefix="/orcamentos")

VALIDADE_DIAS_PADRAO = 15
ORCAMENTOS_POR_PAGINA = 30


def _slug(texto):
    texto = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"[^a-zA-Z0-9]+", "-", texto).strip("-")
    return texto or "cliente"


def _nome_arquivo_pdf(cliente_nome):
    return f"orcamento-{_slug(cliente_nome)}-AgroTech.pdf"


def _quantidade_segura(texto):
    digitos = "".join(c for c in (texto or "") if c.isdigit())
    return max(1, int(digitos)) if digitos else 1


def _data_br(data_iso):
    if not data_iso:
        return ""
    try:
        return datetime.strptime(data_iso, "%Y-%m-%d").strftime("%d/%m/%y")
    except ValueError:
        return data_iso


def _data_hora_br(texto_iso):
    if not texto_iso:
        return ""
    try:
        return datetime.strptime(texto_iso, "%Y-%m-%dT%H:%M:%S").strftime(
            "%d/%m/%y, às %H:%M"
        )
    except ValueError:
        return texto_iso


def _buscar_sugestoes_itens():
    db = get_db()
    linhas = db.execute(
        """
        SELECT descricao, preco_centavos
        FROM (
            SELECT descricao, preco_centavos,
                   ROW_NUMBER() OVER (PARTITION BY descricao ORDER BY id DESC) AS rn
            FROM itens
        )
        WHERE rn = 1
        ORDER BY descricao COLLATE NOCASE
        LIMIT 300
        """
    ).fetchall()
    return {linha["descricao"]: linha["preco_centavos"] for linha in linhas}


def _buscar_sugestoes_clientes():
    """Nome -> último telefone/cidade usados por esse cliente, pra preencher
    o resto do formulário quando o usuário escolhe um nome já conhecido.
    """
    db = get_db()
    linhas = db.execute(
        """
        SELECT cliente_nome, telefone, cidade
        FROM (
            SELECT cliente_nome, telefone, cidade,
                   ROW_NUMBER() OVER (PARTITION BY cliente_nome ORDER BY id DESC) AS rn
            FROM orcamentos
        )
        WHERE rn = 1
        ORDER BY cliente_nome COLLATE NOCASE
        LIMIT 300
        """
    ).fetchall()
    return {
        linha["cliente_nome"]: {
            "telefone": linha["telefone"] or "",
            "cidade": linha["cidade"] or "",
        }
        for linha in linhas
    }


def _buscar_sugestoes_veiculos():
    db = get_db()
    linhas = db.execute(
        """
        SELECT DISTINCT veiculo FROM orcamentos
        WHERE veiculo IS NOT NULL AND veiculo != ''
        ORDER BY veiculo COLLATE NOCASE
        LIMIT 300
        """
    ).fetchall()
    return [linha["veiculo"] for linha in linhas]


def _buscar_sugestoes_cidades():
    db = get_db()
    linhas = db.execute(
        """
        SELECT DISTINCT cidade FROM orcamentos
        WHERE cidade IS NOT NULL AND cidade != ''
        ORDER BY cidade COLLATE NOCASE
        LIMIT 300
        """
    ).fetchall()
    return [linha["cidade"] for linha in linhas]


def _buscar_orcamento_ou_404(orcamento_id):
    orcamento = get_db().execute(
        "SELECT * FROM orcamentos WHERE id = ?", (orcamento_id,)
    ).fetchone()
    if orcamento is None:
        abort(404)
    return orcamento


def _buscar_itens(orcamento_id):
    return get_db().execute(
        "SELECT * FROM itens WHERE orcamento_id = ? ORDER BY ordem, id",
        (orcamento_id,),
    ).fetchall()


def _buscar_ultimo_envio(orcamento_id):
    return get_db().execute(
        """
        SELECT id, enviado_em FROM pdf_enviados
        WHERE orcamento_id = ?
        ORDER BY enviado_em DESC, id DESC
        LIMIT 1
        """,
        (orcamento_id,),
    ).fetchone()


def _montar_contexto_formulario(modo, orcamento=None, itens=None):
    if orcamento is None:
        orcamento = {
            "id": None,
            "cliente_nome": "",
            "telefone": "",
            "cidade": "",
            "veiculo": "",
            "data": hoje().isoformat(),
        }
    else:
        orcamento = dict(orcamento)

    if itens is None:
        itens_contexto = [{"descricao": "", "quantidade": 1, "preco_formatado": ""}]
        subtotal = 0
    else:
        itens_contexto = [
            {
                "descricao": item["descricao"],
                "quantidade": item["quantidade"],
                "preco_formatado": centavos_para_reais(item["preco_centavos"]),
                "total_formatado": centavos_para_reais(
                    item["quantidade"] * item["preco_centavos"]
                ),
            }
            for item in itens
        ]
        subtotal = sum(item["quantidade"] * item["preco_centavos"] for item in itens)

    return {
        "modo": modo,
        "orcamento": orcamento,
        "itens": itens_contexto,
        "subtotal_formatado": centavos_para_reais(subtotal),
        "total_formatado": centavos_para_reais(subtotal),
        "sugestoes": _buscar_sugestoes_itens(),
        "sugestoes_clientes": _buscar_sugestoes_clientes(),
        "sugestoes_veiculos": _buscar_sugestoes_veiculos(),
        "sugestoes_cidades": _buscar_sugestoes_cidades(),
    }


def _contexto_a_partir_do_form(modo, orcamento_id, form):
    """Reconstrói o contexto do formulário a partir do que o usuário acabou
    de digitar (não do banco), pra re-exibir a tela de erro sem apagar nada
    que ele já tinha preenchido.
    """
    orcamento = {
        "id": orcamento_id,
        "cliente_nome": form.get("nome", "").strip(),
        "telefone": form.get("telefone", "").strip(),
        "cidade": form.get("cidade", "").strip(),
        "veiculo": form.get("veiculo", "").strip(),
        "data": form.get("data", "").strip() or hoje().isoformat(),
    }

    subtotal = 0
    itens_contexto = []
    for descricao, quantidade_str, preco_str in zip(
        form.getlist("item_descricao"),
        form.getlist("item_quantidade"),
        form.getlist("item_preco"),
    ):
        quantidade = _quantidade_segura(quantidade_str)
        preco_centavos = string_para_centavos(preco_str)
        subtotal += quantidade * preco_centavos
        itens_contexto.append(
            {
                "descricao": descricao,
                "quantidade": quantidade,
                "preco_formatado": centavos_para_reais(preco_centavos),
                "total_formatado": centavos_para_reais(quantidade * preco_centavos),
            }
        )
    if not itens_contexto:
        itens_contexto = [{"descricao": "", "quantidade": 1, "preco_formatado": ""}]

    return {
        "modo": modo,
        "orcamento": orcamento,
        "itens": itens_contexto,
        "subtotal_formatado": centavos_para_reais(subtotal),
        "total_formatado": centavos_para_reais(subtotal),
        "sugestoes": _buscar_sugestoes_itens(),
        "sugestoes_clientes": _buscar_sugestoes_clientes(),
        "sugestoes_veiculos": _buscar_sugestoes_veiculos(),
        "sugestoes_cidades": _buscar_sugestoes_cidades(),
    }


def _dados_pdf_a_partir_do_form(form):
    """Monta (orcamento, itens) a partir do form atual, só pra gerar um PDF
    de pré-visualização — nada disso é salvo no banco.
    """
    itens = []
    for descricao, quantidade_str, preco_str in zip(
        form.getlist("item_descricao"),
        form.getlist("item_quantidade"),
        form.getlist("item_preco"),
    ):
        descricao = descricao.strip()
        if not descricao:
            continue
        itens.append(
            {
                "descricao": descricao,
                "quantidade": _quantidade_segura(quantidade_str),
                "preco_centavos": string_para_centavos(preco_str),
            }
        )

    orcamento = {
        "cliente_nome": form.get("nome", "").strip(),
        "telefone": form.get("telefone", "").strip(),
        "cidade": form.get("cidade", "").strip(),
        "veiculo": form.get("veiculo", "").strip(),
        "data": form.get("data", "").strip() or hoje().isoformat(),
        "validade_dias": int(
            obter_configuracao("validade_dias_padrao", VALIDADE_DIAS_PADRAO)
        ),
    }
    return orcamento, itens


@bp.route("/pre-visualizar", methods=["POST"])
@login_required
def pre_visualizar():
    """Gera o PDF do que está no formulário agora (sem salvar nada), pra
    quem quiser abrir/imprimir o PDF de verdade antes de salvar.
    """
    validate_csrf_or_abort()
    orcamento, itens = _dados_pdf_a_partir_do_form(request.form)
    pdf_bytes = gerar_pdf_orcamento(orcamento, itens)
    return Response(pdf_bytes, mimetype="application/pdf")


@bp.route("/pre-visualizar.png", methods=["POST"])
@login_required
def pre_visualizar_png():
    """Imagem (PNG) do que está no formulário agora (sem salvar nada), pra
    mostrar na pré-visualização ao lado/abaixo do formulário — não depende
    do visualizador de PDF do navegador.
    """
    validate_csrf_or_abort()
    orcamento, itens = _dados_pdf_a_partir_do_form(request.form)
    pdf_bytes = gerar_pdf_orcamento(orcamento, itens)
    png_bytes = gerar_preview_png(pdf_bytes)
    resposta = Response(png_bytes, mimetype="image/png")
    resposta.headers["Cache-Control"] = "no-store"
    return resposta


@bp.route("/buscar-por-veiculo")
@login_required
def buscar_por_veiculo():
    """Orçamentos antigos cujo veículo bate com o texto digitado, de
    qualquer cliente (o mesmo modelo de trator costuma levar os mesmos
    itens, não importa de quem é) — pra oferecer "copiar itens de algum
    abaixo" enquanto o usuário digita o veículo.
    """
    veiculo = request.args.get("veiculo", "").strip()
    excluir_id = request.args.get("excluir_id", type=int)
    if len(veiculo) < 2:
        return jsonify({"resultados": []})

    sql = """
        SELECT id, veiculo, cliente_nome, data
        FROM orcamentos
        WHERE veiculo LIKE '%' || ? || '%' COLLATE NOCASE
    """
    params = [veiculo]
    if excluir_id:
        sql += " AND id != ?"
        params.append(excluir_id)
    sql += " ORDER BY id DESC LIMIT 20"

    linhas = get_db().execute(sql, params).fetchall()
    resultados = []
    for linha in linhas:
        itens = _buscar_itens(linha["id"])
        if not itens:
            continue
        resultados.append(
            {
                "id": linha["id"],
                "veiculo": linha["veiculo"],
                "cliente_nome": linha["cliente_nome"],
                "data_formatada": _data_br(linha["data"]),
                "itens": [
                    {
                        "descricao": item["descricao"],
                        "quantidade": item["quantidade"],
                        "preco_formatado": centavos_para_reais(item["preco_centavos"]),
                    }
                    for item in itens
                ],
            }
        )

    return jsonify({"resultados": resultados})


@bp.route("")
@login_required
def lista():
    busca = request.args.get("q", "").strip()
    pagina = max(1, request.args.get("pagina", 1, type=int) or 1)
    db = get_db()

    sql_base = " FROM orcamentos o"
    where = ""
    params = []
    if busca:
        where = """
            WHERE o.cliente_nome LIKE ? OR o.telefone LIKE ?
               OR o.cidade LIKE ? OR o.veiculo LIKE ?
        """
        termo = f"%{busca}%"
        params = [termo, termo, termo, termo]

    total = db.execute(
        "SELECT COUNT(*)" + sql_base + where, params
    ).fetchone()[0]
    total_paginas = max(1, -(-total // ORCAMENTOS_POR_PAGINA))
    pagina = min(pagina, total_paginas)

    sql = (
        """
        SELECT o.id, o.cliente_nome, o.telefone, o.cidade, o.veiculo, o.data,
               COALESCE((
                   SELECT SUM(quantidade * preco_centavos) FROM itens WHERE orcamento_id = o.id
               ), 0) AS subtotal_centavos
        """
        + sql_base
        + where
        + " ORDER BY o.data DESC, o.id DESC LIMIT ? OFFSET ?"
    )
    linhas = db.execute(
        sql, params + [ORCAMENTOS_POR_PAGINA, (pagina - 1) * ORCAMENTOS_POR_PAGINA]
    ).fetchall()

    orcamentos = []
    for linha in linhas:
        total_centavos = linha["subtotal_centavos"]
        orcamentos.append(
            {
                "id": linha["id"],
                "cliente_nome": linha["cliente_nome"],
                "telefone": linha["telefone"],
                "cidade": linha["cidade"],
                "veiculo": linha["veiculo"],
                "data_formatada": _data_br(linha["data"]),
                "total_formatado": centavos_para_reais(total_centavos),
            }
        )

    return render_template(
        "lista.html",
        orcamentos=orcamentos,
        busca=busca,
        pagina=pagina,
        total_paginas=total_paginas,
    )


@bp.route("/novo", methods=["GET", "POST"])
@login_required
def novo():
    if request.method == "POST":
        validate_csrf_or_abort()
        return _salvar(orcamento_id=None)
    return render_template("formulario.html", **_montar_contexto_formulario("novo"))


@bp.route("/<int:orcamento_id>")
@login_required
def detalhe(orcamento_id):
    """Os dados do cliente/itens/total aparecem só na imagem de
    pré-visualização (gerada a partir do PDF) — não precisa repetir em
    texto aqui também.
    """
    orcamento = _buscar_orcamento_ou_404(orcamento_id)
    ultimo_envio = _buscar_ultimo_envio(orcamento_id)

    contexto_orcamento = dict(orcamento)
    contexto_orcamento["data_formatada"] = _data_br(orcamento["data"])
    contexto_orcamento["nome_arquivo_pdf"] = _nome_arquivo_pdf(orcamento["cliente_nome"])

    # "editado em" só importa pro cliente se o orçamento mudou DEPOIS de
    # já ter sido enviado pra ele — sem envio nenhum ainda, editar é só
    # ajustar o rascunho, não há nada que ele já recebeu pra ficar
    # desatualizado.
    editado_depois_do_envio = bool(
        orcamento["editado_em"]
        and ultimo_envio
        and orcamento["editado_em"] > ultimo_envio["enviado_em"]
    )
    contexto_orcamento["mostrar_editado_em"] = editado_depois_do_envio
    contexto_orcamento["editado_em_formatado"] = _data_hora_br(orcamento["editado_em"])

    if ultimo_envio:
        contexto_orcamento["enviado_em_formatado"] = _data_hora_br(
            ultimo_envio["enviado_em"]
        )

    return render_template("detalhe.html", orcamento=contexto_orcamento)


@bp.route("/<int:orcamento_id>/pdf")
@login_required
def pdf(orcamento_id):
    orcamento = _buscar_orcamento_ou_404(orcamento_id)
    itens = _buscar_itens(orcamento_id)
    pdf_bytes = gerar_pdf_orcamento(orcamento, itens)
    resposta = Response(pdf_bytes, mimetype="application/pdf")
    resposta.headers["Content-Disposition"] = (
        f'inline; filename="{_nome_arquivo_pdf(orcamento["cliente_nome"])}"'
    )
    return resposta


@bp.route("/<int:orcamento_id>/preview.png")
@login_required
def preview_png(orcamento_id):
    """Imagem (PNG) do orçamento pronto, pra mostrar na tela de detalhe de
    forma garantida — não depende do visualizador de PDF do navegador.
    """
    orcamento = _buscar_orcamento_ou_404(orcamento_id)
    itens = _buscar_itens(orcamento_id)
    pdf_bytes = gerar_pdf_orcamento(orcamento, itens)
    png_bytes = gerar_preview_png(pdf_bytes)
    resposta = Response(png_bytes, mimetype="image/png")
    resposta.headers["Cache-Control"] = "no-store"
    return resposta


@bp.route("/<int:orcamento_id>/marcar-enviado", methods=["POST"])
@login_required
def marcar_enviado(orcamento_id):
    """Gera o PDF de novo (nunca confia em bytes vindos do navegador) e
    guarda essa cópia em pdf_enviados, com a data/hora de agora — é o
    "enviei pro cliente" que a tela de detalhe mostra depois.

    Mantém só a cópia mais recente por orçamento: as anteriores são
    apagadas, pra não acumular PDF repetido no banco (disco é curto no
    plano grátis do PythonAnywhere).
    """
    validate_csrf_or_abort()
    orcamento = _buscar_orcamento_ou_404(orcamento_id)
    itens = _buscar_itens(orcamento_id)
    pdf_bytes = gerar_pdf_orcamento(orcamento, itens)

    agora_str = agora().strftime("%Y-%m-%dT%H:%M:%S")
    db = get_db()
    db.execute("DELETE FROM pdf_enviados WHERE orcamento_id = ?", (orcamento_id,))
    db.execute(
        "INSERT INTO pdf_enviados (orcamento_id, enviado_em, arquivo) VALUES (?, ?, ?)",
        (orcamento_id, agora_str, pdf_bytes),
    )
    db.commit()

    return jsonify(
        {
            "enviado_em_formatado": _data_hora_br(agora_str),
            "url_pdf_enviado": url_for(
                "orcamentos.pdf_enviado", orcamento_id=orcamento_id
            ),
        }
    )


@bp.route("/<int:orcamento_id>/pdf-enviado")
@login_required
def pdf_enviado(orcamento_id):
    orcamento = _buscar_orcamento_ou_404(orcamento_id)
    ultimo_envio = get_db().execute(
        """
        SELECT arquivo FROM pdf_enviados
        WHERE orcamento_id = ?
        ORDER BY enviado_em DESC, id DESC
        LIMIT 1
        """,
        (orcamento_id,),
    ).fetchone()
    if ultimo_envio is None:
        abort(404)

    resposta = Response(ultimo_envio["arquivo"], mimetype="application/pdf")
    resposta.headers["Content-Disposition"] = (
        f'inline; filename="{_nome_arquivo_pdf(orcamento["cliente_nome"])}"'
    )
    return resposta


@bp.route("/<int:orcamento_id>/editar", methods=["GET", "POST"])
@login_required
def editar(orcamento_id):
    orcamento = _buscar_orcamento_ou_404(orcamento_id)

    if request.method == "POST":
        validate_csrf_or_abort()
        return _salvar(orcamento_id=orcamento_id)

    itens = _buscar_itens(orcamento_id)
    return render_template(
        "formulario.html",
        **_montar_contexto_formulario("editar", orcamento=orcamento, itens=itens),
    )


@bp.route("/<int:orcamento_id>/excluir", methods=["POST"])
@login_required
def excluir(orcamento_id):
    validate_csrf_or_abort()
    _buscar_orcamento_ou_404(orcamento_id)
    db = get_db()
    db.execute("DELETE FROM orcamentos WHERE id = ?", (orcamento_id,))
    db.commit()
    return redirect(url_for("orcamentos.lista"))


def _salvar(orcamento_id):
    form = request.form

    cliente_nome = form.get("nome", "").strip()
    if not cliente_nome:
        if orcamento_id:
            _buscar_orcamento_ou_404(orcamento_id)  # 404 se o id não existir
        contexto = _contexto_a_partir_do_form(
            "editar" if orcamento_id else "novo", orcamento_id, form
        )
        contexto["erro"] = "Informe o nome do cliente."
        return render_template("formulario.html", **contexto), 400

    telefone = form.get("telefone", "").strip()
    cidade = form.get("cidade", "").strip()
    veiculo = form.get("veiculo", "").strip()
    data_str = form.get("data", "").strip() or hoje().isoformat()

    descricoes = form.getlist("item_descricao")
    quantidades = form.getlist("item_quantidade")
    precos = form.getlist("item_preco")

    itens = []
    for descricao, quantidade_str, preco_str in zip(descricoes, quantidades, precos):
        descricao = descricao.strip()
        if not descricao:
            continue
        quantidade = _quantidade_segura(quantidade_str)
        preco_centavos = string_para_centavos(preco_str)
        itens.append((descricao, quantidade, preco_centavos))

    db = get_db()
    agora_str = agora().strftime("%Y-%m-%dT%H:%M:%S")

    if orcamento_id is None:
        cursor = db.execute(
            """
            INSERT INTO orcamentos
                (cliente_nome, telefone, cidade, veiculo, data,
                 validade_dias, criado_em, criado_por)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cliente_nome,
                telefone,
                cidade,
                veiculo,
                data_str,
                int(obter_configuracao("validade_dias_padrao", VALIDADE_DIAS_PADRAO)),
                agora_str,
                g.usuario["id"],
            ),
        )
        orcamento_id = cursor.lastrowid
    else:
        db.execute(
            """
            UPDATE orcamentos
            SET cliente_nome = ?, telefone = ?, cidade = ?, veiculo = ?, data = ?,
                editado_em = ?
            WHERE id = ?
            """,
            (
                cliente_nome,
                telefone,
                cidade,
                veiculo,
                data_str,
                agora_str,
                orcamento_id,
            ),
        )
        db.execute("DELETE FROM itens WHERE orcamento_id = ?", (orcamento_id,))

    for ordem, (descricao, quantidade, preco_centavos) in enumerate(itens):
        db.execute(
            """
            INSERT INTO itens (orcamento_id, descricao, quantidade, preco_centavos, ordem)
            VALUES (?, ?, ?, ?, ?)
            """,
            (orcamento_id, descricao, quantidade, preco_centavos, ordem),
        )

    db.commit()
    return redirect(url_for("orcamentos.detalhe", orcamento_id=orcamento_id))
