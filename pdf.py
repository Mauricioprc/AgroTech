"""Geração do PDF do orçamento, igual ao modelo de papel.

Desenhado direto num Canvas do reportlab (sem Platypus) porque a regra de
ajuste de fonte/paginação (ver CLAUDE.md) precisa medir a altura real do
conteúdo pra decidir entre tamanho normal, compacto ou várias páginas —
mais fácil de controlar desenhando à mão do que deixando o reportlab
"fluir" o conteúdo sozinho.
"""

import io
import os

import pypdfium2 as pdfium
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from dinheiro import centavos_para_reais

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FONTES_DIR = os.path.join(BASE_DIR, "static", "fonts")
IMG_DIR = os.path.join(BASE_DIR, "static", "img")

FONTE = "Vera"
FONTE_NEGRITO = "Vera-Bold"
FONTE_ITALICO = "Vera-Italic"
FONTE_NEGRITO_ITALICO = "Vera-BoldItalic"

_FONTES_REGISTRADAS = False


def _registrar_fontes():
    global _FONTES_REGISTRADAS
    if _FONTES_REGISTRADAS:
        return
    pdfmetrics.registerFont(TTFont(FONTE, os.path.join(FONTES_DIR, "Vera.ttf")))
    pdfmetrics.registerFont(TTFont(FONTE_NEGRITO, os.path.join(FONTES_DIR, "VeraBd.ttf")))
    pdfmetrics.registerFont(TTFont(FONTE_ITALICO, os.path.join(FONTES_DIR, "VeraIt.ttf")))
    pdfmetrics.registerFont(
        TTFont(FONTE_NEGRITO_ITALICO, os.path.join(FONTES_DIR, "VeraBI.ttf"))
    )
    _FONTES_REGISTRADAS = True


PAGINA_W, PAGINA_H = A4
MARGEM_X = 42
MARGEM_TOPO = 34
MARGEM_BASE = 34
LARGURA_UTIL = PAGINA_W - 2 * MARGEM_X

COL_QTD = 55
COL_UNIT = 85
COL_TOTAL = 85
COL_DESC = LARGURA_UTIL - COL_QTD - COL_UNIT - COL_TOTAL
LARGURAS_COLUNAS = [COL_QTD, COL_DESC, COL_UNIT, COL_TOTAL]

MODO_NORMAL = {"fonte": 10, "linha": 18}
MODO_COMPACTO = {"fonte": 8, "linha": 14}

ALTURA_CABECALHO_TABELA = 18
ALTURA_GARANTIA = 20
ALTURA_RODAPE = 24
ENDERECO_LINHA_1 = "Av. Dona Alzira Vieira, n° 462, Bairro: Magnólia"
ENDERECO_LINHA_2 = "Boa Esperança - MG 37170-000 · CNPJ 66.091.461/0001-25"
CONTATO_NOME = "Lucas"
CONTATO_TELEFONE = "(35) 9.8892-2507"

# duas linhas: a primeira (alinhada com o nome/endereço) com 3 marcas, a
# segunda, embaixo, centralizada, com as outras 2.
LOGOS_LINHA_1 = [
    ("Logonew-holland.png", "New Holland Agriculture"),
    ("logoBosch.png", "Bosch"),
    ("Logocase.png", "Case IH Agriculture"),
]
LOGOS_LINHA_2 = [
    ("LogoCat.png", "CAT"),
    ("Logodelphi.png", "Delphi"),
]


def _quebrar_linhas(texto, fonte, tamanho, largura_max):
    """Quebra um texto em linhas que cabem em largura_max, em pontos."""
    palavras = (texto or "").split()
    if not palavras:
        return [""]

    linhas = []
    linha_atual = ""
    for palavra in palavras:
        candidata = (linha_atual + " " + palavra).strip()
        if pdfmetrics.stringWidth(candidata, fonte, tamanho) <= largura_max:
            linha_atual = candidata
            continue

        if linha_atual:
            linhas.append(linha_atual)

        # a própria palavra não cabe sozinha: quebra por caractere
        if pdfmetrics.stringWidth(palavra, fonte, tamanho) > largura_max:
            pedaco = ""
            for caractere in palavra:
                candidata_pedaco = pedaco + caractere
                if pdfmetrics.stringWidth(candidata_pedaco, fonte, tamanho) > largura_max and pedaco:
                    linhas.append(pedaco)
                    pedaco = caractere
                else:
                    pedaco = candidata_pedaco
            linha_atual = pedaco
        else:
            linha_atual = palavra

    if linha_atual:
        linhas.append(linha_atual)
    return linhas or [""]


class _LinhaTabela:
    """Uma linha pronta pra desenhar: valores já formatados + altura real."""

    def __init__(self, quantidade, descricao, unitario, total, modo):
        self.quantidade = quantidade
        self.unitario = unitario
        self.total = total
        self.linhas_descricao = _quebrar_linhas(
            descricao, FONTE, modo["fonte"], COL_DESC - 16
        )
        self.altura = max(modo["linha"], len(self.linhas_descricao) * modo["linha"])


def _montar_linhas_itens(itens, modo):
    linhas = []
    for item in itens:
        linhas.append(
            _LinhaTabela(
                quantidade=f"{item['quantidade']:02d}",
                descricao=(item["descricao"] or "").upper(),
                unitario=centavos_para_reais(item["preco_centavos"]),
                total=centavos_para_reais(item["quantidade"] * item["preco_centavos"]),
                modo=modo,
            )
        )
    return linhas


def _altura_bloco_final(modo, incluir_subtotal=True):
    """Altura (em pontos) do que vem depois dos itens: subtotal (logo
    abaixo do último item), total, garantia e rodapé. Só aparece na
    última página.
    """
    altura = 0
    if incluir_subtotal:
        altura += modo["linha"]
    altura += modo["linha"]  # linha do total
    altura += ALTURA_GARANTIA + ALTURA_RODAPE
    return altura


def _altura_disponivel_para_itens(modo, com_bloco_final):
    topo_fixo = MARGEM_TOPO + ALTURA_CABECALHO + ALTURA_INFO_CLIENTE + ALTURA_CABECALHO_TABELA
    disponivel = PAGINA_H - topo_fixo - MARGEM_BASE
    if com_bloco_final:
        disponivel -= _altura_bloco_final(modo)
    return disponivel


ALTURA_CABECALHO = 87  # altura_logo (52) + o espaço fixo abaixo dela até o NOME
ALTURA_INFO_CLIENTE = 54


def _cabe_em_uma_pagina(linhas, modo):
    disponivel = _altura_disponivel_para_itens(modo, com_bloco_final=True)
    altura_itens = sum(linha.altura for linha in linhas)
    return altura_itens <= disponivel, disponivel, altura_itens


def _paginar(linhas, modo):
    """Distribui as linhas de item pelas páginas. A última página reserva
    espaço pro subtotal/total/garantia/rodapé; as anteriores usam toda a
    altura só com itens.
    """
    disponivel_normal = _altura_disponivel_para_itens(modo, com_bloco_final=False)
    paginas = []
    pagina_atual = []
    altura_atual = 0
    for linha in linhas:
        if pagina_atual and altura_atual + linha.altura > disponivel_normal:
            paginas.append(pagina_atual)
            pagina_atual = []
            altura_atual = 0
        pagina_atual.append(linha)
        altura_atual += linha.altura
    paginas.append(pagina_atual)

    # garante espaço pro bloco final na última página; se não couber,
    # empurra o excedente pra uma página nova.
    disponivel_ultima = _altura_disponivel_para_itens(modo, com_bloco_final=True)
    while paginas and sum(l.altura for l in paginas[-1]) > disponivel_ultima:
        excedente = paginas[-1].pop()
        if not paginas[-1]:
            paginas[-1].append(excedente)
            break
        paginas.append([excedente])

    return paginas


def _desenhar_cabecalho(c, orcamento):
    y = PAGINA_H - MARGEM_TOPO
    logo_empresa = os.path.join(IMG_DIR, "LogoAgroTech.png")
    # A logo já traz o nome "AgroTech Mecânica Diesel" desenhado nela — sem
    # repetir em texto ao lado, só a logo (maior) + endereço/contato.
    altura_logo = 52
    largura_logo = altura_logo * ImageReader(logo_empresa).getSize()[0] / ImageReader(logo_empresa).getSize()[1]
    c.drawImage(
        logo_empresa,
        MARGEM_X,
        y - altura_logo,
        width=largura_logo,
        height=altura_logo,
        mask="auto",
    )

    texto_x = MARGEM_X + largura_logo + 10
    centro_y = y - altura_logo / 2
    espaco_linha = 11
    linha1_y = centro_y + espaco_linha
    linha2_y = centro_y
    linha3_y = centro_y - espaco_linha

    c.setFont(FONTE_ITALICO, 7)
    c.drawString(texto_x, linha1_y, ENDERECO_LINHA_1)
    c.drawString(texto_x, linha2_y, ENDERECO_LINHA_2)

    icone_tamanho = 9
    icone_whatsapp = os.path.join(IMG_DIR, "whatsapp.png")
    c.drawImage(
        icone_whatsapp,
        texto_x,
        linha3_y - 1.5,
        width=icone_tamanho,
        height=icone_tamanho,
        mask="auto",
    )
    texto_contato = f"{CONTATO_NOME} · {CONTATO_TELEFONE}"
    texto_contato_x = texto_x + icone_tamanho + 3
    c.setFont(FONTE_NEGRITO_ITALICO, 7)
    c.drawString(texto_contato_x, linha3_y, texto_contato)

    largura_endereco = max(
        pdfmetrics.stringWidth(ENDERECO_LINHA_1, FONTE_ITALICO, 7),
        pdfmetrics.stringWidth(ENDERECO_LINHA_2, FONTE_ITALICO, 7),
        icone_tamanho + 3 + pdfmetrics.stringWidth(texto_contato, FONTE_NEGRITO_ITALICO, 7),
    )

    # logos das marcas em 2 linhas: New Holland/Bosch/Case IH em cima,
    # alinhadas com o nome/endereço; CAT/Delphi embaixo, centralizadas sob
    # a linha de cima. Todas na mesma altura — os arquivos em static/img/
    # já vêm recortados pro conteúdo visível de cada uma (sem a margem
    # branca/transparente ao redor), senão a altura igual não bastaria pra
    # parecerem do mesmo tamanho. A altura se ajusta pra a linha de cima
    # caber no espaço que sobra ao lado do texto da empresa, sem sobrepor
    # (um teto de 16pt pra não ficarem grandes demais quando sobra espaço).
    espaco = 6
    espaco_entre_linhas = 5
    x_direita = MARGEM_X + LARGURA_UTIL
    largura_disponivel = x_direita - (texto_x + largura_endereco) - 12

    def largura_aspecto(arquivo):
        lw, lh = ImageReader(os.path.join(IMG_DIR, arquivo)).getSize()
        return lw / lh

    aspectos_linha1 = [largura_aspecto(arquivo) for arquivo, _nome in LOGOS_LINHA_1]
    altura_pelo_espaco = (
        largura_disponivel - espaco * (len(LOGOS_LINHA_1) - 1)
    ) / sum(aspectos_linha1)
    altura_logos = min(16, altura_pelo_espaco)

    def desenhar_linha_logos(logos, x_inicio, y_topo):
        x = x_inicio
        for arquivo, _nome in logos:
            largura_img = altura_logos * largura_aspecto(arquivo)
            c.drawImage(
                os.path.join(IMG_DIR, arquivo),
                x,
                y_topo - altura_logos,
                width=largura_img,
                height=altura_logos,
                mask="auto",
            )
            x += largura_img + espaco
        return x - espaco  # ponta direita da última logo desenhada

    larguras_linha1 = [altura_logos * a for a in aspectos_linha1]
    largura_linha1 = sum(larguras_linha1) + espaco * (len(LOGOS_LINHA_1) - 1)
    x_inicio_linha1 = x_direita - largura_linha1
    desenhar_linha_logos(LOGOS_LINHA_1, x_inicio_linha1, y)

    larguras_linha2 = [altura_logos * largura_aspecto(a) for a, _n in LOGOS_LINHA_2]
    largura_linha2 = sum(larguras_linha2) + espaco * (len(LOGOS_LINHA_2) - 1)
    centro_linha1 = x_inicio_linha1 + largura_linha1 / 2
    x_inicio_linha2 = centro_linha1 - largura_linha2 / 2
    y_linha2 = y - altura_logos - espaco_entre_linhas
    desenhar_linha_logos(LOGOS_LINHA_2, x_inicio_linha2, y_linha2)

    altura_bloco_logos = altura_logos * 2 + espaco_entre_linhas
    linha_y = y - max(altura_logo, altura_bloco_logos) - 6
    c.setLineWidth(1)
    c.line(MARGEM_X, linha_y, MARGEM_X + LARGURA_UTIL, linha_y)
    return linha_y - 14 - 15  # uma linha a mais de respiro antes do NOME


def _data_br(data_iso):
    try:
        ano, mes, dia = data_iso.split("-")
        return f"{dia} / {mes} / {ano[2:]}"
    except (ValueError, AttributeError):
        return data_iso or ""


def _desenhar_info_cliente(c, orcamento, y):
    tamanho = 11
    c.setFont(FONTE, tamanho)
    c.drawString(MARGEM_X, y, f"NOME = {(orcamento['cliente_nome'] or '').upper()}")
    c.setFont(FONTE_NEGRITO, 13)
    titulo = "ORÇAMENTO"
    largura_titulo = pdfmetrics.stringWidth(titulo, FONTE_NEGRITO, 13)
    c.drawString(MARGEM_X + LARGURA_UTIL - largura_titulo, y - 1, titulo)

    y -= 15
    c.setFont(FONTE, tamanho)
    c.drawString(MARGEM_X, y, f"TEL = {orcamento['telefone'] or '—'}")
    c.drawString(MARGEM_X + 240, y, f"CIDADE = {(orcamento['cidade'] or '—').upper()}")

    y -= 15
    c.drawString(MARGEM_X, y, f"VEÍCULO = {(orcamento['veiculo'] or '—').upper()}")
    c.drawString(MARGEM_X + 240, y, f"DATA = {_data_br(orcamento['data'])}")

    return y - 20


def _desenhar_cabecalho_tabela(c, y, modo):
    x = MARGEM_X
    c.setFont(FONTE_NEGRITO_ITALICO, modo["fonte"])
    titulos = ["QUANT", "DESCRIÇÃO", "UNIT", "TOTAL"]
    for titulo, largura in zip(titulos, LARGURAS_COLUNAS):
        c.rect(x, y - ALTURA_CABECALHO_TABELA, largura, ALTURA_CABECALHO_TABELA)
        largura_texto = pdfmetrics.stringWidth(titulo, FONTE_NEGRITO_ITALICO, modo["fonte"])
        c.drawString(
            x + (largura - largura_texto) / 2,
            y - ALTURA_CABECALHO_TABELA + (ALTURA_CABECALHO_TABELA - modo["fonte"]) / 2 + 2,
            titulo,
        )
        x += largura
    return y - ALTURA_CABECALHO_TABELA


def _desenhar_linha(c, y, altura, valores, modo, negrito_total=False, italico_rotulo=None):
    """valores = [quantidade, linhas_descricao(list), unitario, total]."""
    x = MARGEM_X
    quantidade, linhas_descricao, unitario, total = valores
    c.setFont(FONTE, modo["fonte"])

    for largura in LARGURAS_COLUNAS:
        c.rect(x, y - altura, largura, altura)
        x += largura

    x = MARGEM_X
    if quantidade:
        c.drawString(x + 6, y - modo["fonte"] - 3, quantidade)
    x += COL_QTD

    for i, linha_texto in enumerate(linhas_descricao):
        c.drawString(x + 6, y - modo["fonte"] - 3 - i * modo["linha"], linha_texto)
    x += COL_DESC

    if italico_rotulo:
        c.setFont(FONTE_ITALICO, modo["fonte"])
        c.drawString(x + 6, y - modo["fonte"] - 3, italico_rotulo)
    elif unitario:
        c.drawString(x + 6, y - modo["fonte"] - 3, unitario)
    x += COL_UNIT

    if total:
        c.setFont(FONTE_NEGRITO if negrito_total else FONTE, modo["fonte"])
        c.drawString(x + 6, y - modo["fonte"] - 3, total)

    return y - altura


def _desenhar_garantia_e_rodape(c, y, validade_dias):
    c.setFont(FONTE_NEGRITO, 10)
    c.drawString(MARGEM_X, y - 14, "Garantia de 90 dias por defeito de fábrica")

    rodape_y = MARGEM_BASE
    c.setFont(FONTE_ITALICO, 9)
    c.setFillGray(0.55)
    c.drawString(MARGEM_X, rodape_y, f"Orçamento válido por {validade_dias} dias")
    c.setFillGray(0)
    texto_direita = "Obrigado! Volte Sempre!"
    largura = pdfmetrics.stringWidth(texto_direita, FONTE_ITALICO, 9)
    c.drawString(MARGEM_X + LARGURA_UTIL - largura, rodape_y, texto_direita)


def gerar_pdf_orcamento(orcamento, itens):
    """orcamento: sqlite3.Row da tabela orcamentos. itens: lista de sqlite3.Row da tabela itens.

    Devolve os bytes do PDF pronto.
    """
    _registrar_fontes()

    import io

    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    c.setTitle(f"Orçamento - {orcamento['cliente_nome']}")

    subtotal_centavos = sum(item["quantidade"] * item["preco_centavos"] for item in itens)
    total_centavos = subtotal_centavos

    linhas_normal = _montar_linhas_itens(itens, MODO_NORMAL)
    cabe_normal, disponivel_normal, altura_normal = _cabe_em_uma_pagina(
        linhas_normal, MODO_NORMAL
    )

    if cabe_normal:
        modo = MODO_NORMAL
        linhas = linhas_normal
        paginas = [linhas]
    else:
        linhas_compacto = _montar_linhas_itens(itens, MODO_COMPACTO)
        cabe_compacto, disponivel_compacto, altura_compacto = _cabe_em_uma_pagina(
            linhas_compacto, MODO_COMPACTO
        )
        if cabe_compacto:
            modo = MODO_COMPACTO
            linhas = linhas_compacto
            paginas = [linhas]
        else:
            modo = MODO_NORMAL
            linhas = linhas_normal
            paginas = _paginar(linhas, MODO_NORMAL)

    total_paginas = len(paginas)

    for indice, linhas_pagina in enumerate(paginas):
        pagina_num = indice + 1
        e_ultima = pagina_num == total_paginas

        y = _desenhar_cabecalho(c, orcamento)
        y = _desenhar_info_cliente(c, orcamento, y)

        if total_paginas > 1:
            c.setFont(FONTE_ITALICO, 9)
            c.drawRightString(
                MARGEM_X + LARGURA_UTIL, y + 14, f"Pág. {pagina_num}/{total_paginas}"
            )

        y = _desenhar_cabecalho_tabela(c, y, modo)

        for linha in linhas_pagina:
            y = _desenhar_linha(
                c,
                y,
                linha.altura,
                [linha.quantidade, linha.linhas_descricao, linha.unitario, linha.total],
                modo,
            )

        if e_ultima:
            # o subtotal vai logo na linha de baixo do último item, sem
            # preencher o espaço sobrando com linhas em branco
            y = _desenhar_linha(
                c,
                y,
                modo["linha"],
                ["", [""], "", centavos_para_reais(subtotal_centavos)],
                modo,
                negrito_total=True,
                italico_rotulo="SUBTOTAL",
            )

            y = _desenhar_linha(
                c,
                y,
                modo["linha"],
                ["", [""], "", centavos_para_reais(total_centavos)],
                modo,
                negrito_total=True,
                italico_rotulo="TOTAL",
            )

            _desenhar_garantia_e_rodape(c, y, orcamento["validade_dias"])

        c.showPage()

    c.save()
    return buffer.getvalue()


ESCALA_PREVIEW_PNG = 2.0  # ~144 DPI: nítido o bastante pra ler no celular
ESPACO_ENTRE_PAGINAS_PREVIEW = 12  # px, só quando o orçamento tem mais de 1 página


def gerar_preview_png(pdf_bytes):
    """Renderiza o PDF (todas as páginas, empilhadas) como uma única imagem
    PNG — usado na tela de detalhe pra mostrar o orçamento pronto, sem
    depender do visualizador de PDF nativo do navegador (inconsistente
    entre aparelhos, principalmente no Android).
    """
    documento = pdfium.PdfDocument(pdf_bytes)
    try:
        paginas = [
            pagina.render(scale=ESCALA_PREVIEW_PNG).to_pil() for pagina in documento
        ]
    finally:
        documento.close()

    if len(paginas) == 1:
        imagem_final = paginas[0]
    else:
        largura = max(p.width for p in paginas)
        altura = (
            sum(p.height for p in paginas)
            + ESPACO_ENTRE_PAGINAS_PREVIEW * (len(paginas) - 1)
        )
        imagem_final = Image.new("RGB", (largura, altura), "white")
        y = 0
        for pagina in paginas:
            imagem_final.paste(pagina, (0, y))
            y += pagina.height + ESPACO_ENTRE_PAGINAS_PREVIEW

    saida = io.BytesIO()
    imagem_final.save(saida, format="PNG")
    return saida.getvalue()
