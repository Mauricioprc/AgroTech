"""Geração do PDF do orçamento, no modelo do talão de papel do AgroTech.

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
MARGEM_X = 26
MARGEM_TOPO = 30
MARGEM_BASE = 30
LARGURA_UTIL = PAGINA_W - 2 * MARGEM_X

# Tabela com só 2 colunas (descrição + valor já totalizado da linha) — igual
# ao talão de papel, sem colunas separadas de quantidade/unitário.
COL_VALOR = 95
COL_DESC = LARGURA_UTIL - COL_VALOR
LARGURAS_COLUNAS = [COL_DESC, COL_VALOR]

MODO_NORMAL = {"fonte": 10, "linha": 18}
MODO_COMPACTO = {"fonte": 8, "linha": 14}

ALTURA_CABECALHO_TABELA = 18
ALTURA_GARANTIA = 16
ALTURA_RODAPE = 46  # linha de validade + banda final "Agradecemos a preferência"

COR_PRETO = (0.102, 0.102, 0.102)  # #1A1A1A, igual ao --preto do app

ENDERECO = "Av. Dona Alzira Vieira, 462 - Magnólia"
CIDADE_UF_CEP = "Boa Esperança - MG, 37170-000"
CNPJ = "CNPJ: 66.091.461/0001-25"
CONTATO_NOME = "Lucas"
CONTATO_TELEFONE = "(35) 9.8892-2507"
TEXTO_GARANTIA = "Garantia de 90 dias por defeito de montagem"
TEXTO_AGRADECIMENTO = "AGRADECEMOS A PREFERÊNCIA."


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


def _descricao_com_quantidade(item):
    descricao = (item["descricao"] or "").upper()
    if item["quantidade"] and item["quantidade"] != 1:
        return f"{item['quantidade']}x {descricao}"
    return descricao


class _LinhaTabela:
    """Uma linha pronta pra desenhar: valor já formatado + altura real."""

    def __init__(self, descricao, valor, modo):
        self.valor = valor
        self.linhas_descricao = _quebrar_linhas(
            descricao, FONTE, modo["fonte"], COL_DESC - 16
        )
        self.altura = max(modo["linha"], len(self.linhas_descricao) * modo["linha"])


def _montar_linhas_itens(itens, modo):
    return [
        _LinhaTabela(
            descricao=_descricao_com_quantidade(item),
            valor=centavos_para_reais(item["quantidade"] * item["preco_centavos"]),
            modo=modo,
        )
        for item in itens
    ]


def _altura_bloco_final(modo):
    """Altura (em pontos) do que vem depois dos itens: linha do TOTAL,
    garantia e rodapé. Só aparece na última página.
    """
    return modo["linha"] + ALTURA_GARANTIA + ALTURA_RODAPE


def _altura_disponivel_para_itens(modo, com_bloco_final):
    topo_fixo = MARGEM_TOPO + ALTURA_CABECALHO + ALTURA_INFO_CLIENTE + ALTURA_CABECALHO_TABELA
    disponivel = PAGINA_H - topo_fixo - MARGEM_BASE
    if com_bloco_final:
        disponivel -= _altura_bloco_final(modo)
    return disponivel


# Deriva de _desenhar_cabecalho: conteúdo (100) + respiro até o cliente (24).
ALTURA_CABECALHO = 124
ALTURA_INFO_CLIENTE = 56


def _cabe_em_uma_pagina(linhas, modo):
    disponivel = _altura_disponivel_para_itens(modo, com_bloco_final=True)
    altura_itens = sum(linha.altura for linha in linhas)
    return altura_itens <= disponivel, disponivel, altura_itens


def _paginar(linhas, modo):
    """Distribui as linhas de item pelas páginas. A última página reserva
    espaço pro total/garantia/rodapé; as anteriores usam toda a altura só
    com itens.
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
    """Topo totalmente preto (sem cards): a logo (já com fundo preto) solta
    à esquerda, e os dados de contato em branco encostados na margem
    direita, sem caixa nem etiqueta por trás.
    """
    # A faixa preta ocupa também a margem do topo (vai até a borda da
    # página) — só o conteúdo (logo/texto) fica na parte de baixo da faixa,
    # respeitando a margem lateral. Logo e texto ficam centralizados
    # verticalmente dentro dela (em vez de espremidos lá embaixo).
    conteudo_altura = 90
    banda_altura = MARGEM_TOPO + conteudo_altura
    banda_y = PAGINA_H - banda_altura
    centro_y = banda_y + conteudo_altura / 2

    # Preto puro (0,0,0), igual ao fundo da logo, pra não aparecer uma
    # borda/retângulo em volta dela.
    c.setFillColorRGB(0, 0, 0)
    c.rect(0, banda_y, PAGINA_W, banda_altura, stroke=0, fill=1)

    # A logo já tem fundo preto — desenhada direto na banda, sem card atrás,
    # bem encostada na margem esquerda, próxima do topo da faixa (maior e
    # mais pra cima do que centralizada).
    pad_x = 20
    pad_topo = -10
    pad_baixo = 5
    logo_arquivo = os.path.join(IMG_DIR, "LogoAgroTech-preto.png")
    logo_w_px, logo_h_px = ImageReader(logo_arquivo).getSize()
    logo_altura = conteudo_altura - pad_topo - pad_baixo
    logo_largura = logo_altura * logo_w_px / logo_h_px
    c.drawImage(
        logo_arquivo,
        MARGEM_X + pad_x,
        banda_y + pad_baixo,
        width=logo_largura,
        height=logo_altura,
        mask="auto",
    )

    # Dados de contato em branco, sem caixa, bem encostados na margem direita.
    # Só 4 linhas (endereço e cidade/CEP juntos numa linha só) pra não ficar
    # apertado, bloco um pouco acima do centro da faixa.
    direita_x = MARGEM_X + LARGURA_UTIL
    espaco_linha = 15
    linha1_y = centro_y + 2.2 * espaco_linha

    c.setFillColorRGB(1, 1, 1)
    c.setFont(FONTE_NEGRITO, 13)
    c.drawRightString(direita_x, linha1_y, "AgroTech Mecânica Diesel")

    c.setFont(FONTE, 9)
    c.drawRightString(
        direita_x, linha1_y - espaco_linha, f"{ENDERECO} – {CIDADE_UF_CEP}"
    )
    c.drawRightString(direita_x, linha1_y - 2 * espaco_linha, CNPJ)

    linha_contato_y = linha1_y - 3 * espaco_linha
    fonte_contato = 10.5
    c.setFont(FONTE_NEGRITO, fonte_contato)
    texto_contato = f"{CONTATO_NOME} · {CONTATO_TELEFONE}"
    largura_contato = pdfmetrics.stringWidth(texto_contato, FONTE_NEGRITO, fonte_contato)
    icone_tamanho = 17
    icone_x = direita_x - largura_contato - icone_tamanho - 5
    # Ícone centralizado na altura do texto (texto sobe ~70% do seu tamanho
    # a partir da linha de base; o ícone desce a diferença pra ficar no meio).
    icone_y = linha_contato_y - (icone_tamanho - fonte_contato * 0.7) / 2
    c.drawImage(
        os.path.join(IMG_DIR, "whatsapp.png"),
        icone_x,
        icone_y,
        width=icone_tamanho,
        height=icone_tamanho,
        mask="auto",
    )
    c.drawString(icone_x + icone_tamanho + 5, linha_contato_y, texto_contato)

    c.setFillColorRGB(0, 0, 0)
    return banda_y - 24


def _data_br(data_iso):
    try:
        ano, mes, dia = data_iso.split("-")
        return f"{dia}/{mes}/{ano[2:]}"
    except (ValueError, AttributeError):
        return data_iso or ""


def _desenhar_info_cliente(c, orcamento, y):
    tamanho = 11
    coluna_2 = MARGEM_X + LARGURA_UTIL * 0.52

    c.setFont(FONTE_NEGRITO, 16)
    titulo = "ORÇAMENTO"
    largura_titulo = pdfmetrics.stringWidth(titulo, FONTE_NEGRITO, 16)
    c.drawString(MARGEM_X + LARGURA_UTIL - largura_titulo, y, titulo)

    c.setFont(FONTE, tamanho)
    c.drawString(MARGEM_X, y, f"Cliente: {(orcamento['cliente_nome'] or '').upper()}")

    y -= 18
    c.drawString(MARGEM_X, y, f"Veículo: {(orcamento['veiculo'] or '—').upper()}")
    c.drawString(coluna_2, y, f"Telefone: {(orcamento['telefone'] or '—').upper()}")

    y -= 18
    c.drawString(MARGEM_X, y, f"Cidade: {(orcamento['cidade'] or '—').upper()}")
    c.drawString(coluna_2, y, f"Data: {_data_br(orcamento['data'])}")

    return y - 20


def _desenhar_cabecalho_tabela(c, y, modo):
    """Fundo preto com a mesma divisória vertical das linhas da tabela
    (pra não parecer colunas de tamanhos diferentes), texto centralizado
    em cada coluna."""
    altura = ALTURA_CABECALHO_TABELA
    y_base = y - altura

    c.setFillColorRGB(*COR_PRETO)
    c.rect(MARGEM_X, y_base, LARGURA_UTIL, altura, stroke=0, fill=1)

    c.setStrokeColorRGB(1, 1, 1)
    c.line(MARGEM_X + COL_DESC, y_base, MARGEM_X + COL_DESC, y)
    c.setStrokeColorRGB(0, 0, 0)

    c.setFillColorRGB(1, 1, 1)
    c.setFont(FONTE_NEGRITO, modo["fonte"])
    texto_y = y_base + (altura - modo["fonte"]) / 2 + 2

    x = MARGEM_X
    for titulo, largura in zip(["DESCRIÇÃO", "VALOR (R$)"], LARGURAS_COLUNAS):
        largura_texto = pdfmetrics.stringWidth(titulo, FONTE_NEGRITO, modo["fonte"])
        c.drawString(x + (largura - largura_texto) / 2, texto_y, titulo)
        x += largura

    c.setFillColorRGB(0, 0, 0)
    return y_base


def _desenhar_linha(c, y, altura, linhas_descricao, valor, modo, negrito=False, rotulo=None):
    """linhas_descricao: lista de linhas de texto da descrição (ou [""] em branco)."""
    x = MARGEM_X
    c.setFont(FONTE, modo["fonte"])

    for largura in LARGURAS_COLUNAS:
        c.rect(x, y - altura, largura, altura)
        x += largura

    x = MARGEM_X
    if rotulo:
        c.setFont(FONTE_NEGRITO, modo["fonte"])
        largura_rotulo = pdfmetrics.stringWidth(rotulo, FONTE_NEGRITO, modo["fonte"])
        c.drawString(x + COL_DESC - largura_rotulo - 10, y - modo["fonte"] - 3, rotulo)
    else:
        for i, linha_texto in enumerate(linhas_descricao):
            c.drawString(x + 8, y - modo["fonte"] - 3 - i * modo["linha"], linha_texto)
    x += COL_DESC

    if valor:
        c.setFont(FONTE_NEGRITO if negrito else FONTE, modo["fonte"])
        c.drawString(x + 8, y - modo["fonte"] - 3, valor)

    return y - altura


def _desenhar_garantia_e_rodape(c, y, orcamento):
    c.setFont(FONTE_NEGRITO, 10)
    c.drawString(MARGEM_X, y - 14, TEXTO_GARANTIA)

    c.setFillColorRGB(0.45, 0.45, 0.45)
    c.setFont(FONTE, 8)
    dias = orcamento["validade_dias"] or 15
    c.drawString(MARGEM_X, y - 30, f"Orçamento válido por {dias} dias")
    c.setFillColorRGB(0, 0, 0)

    banda_altura = 26
    banda_y = MARGEM_BASE
    c.setFillColorRGB(*COR_PRETO)
    c.roundRect(MARGEM_X, banda_y, LARGURA_UTIL, banda_altura, 6, stroke=0, fill=1)
    c.setFillColorRGB(1, 1, 1)
    c.setFont(FONTE_NEGRITO, 10)
    largura_texto = pdfmetrics.stringWidth(TEXTO_AGRADECIMENTO, FONTE_NEGRITO, 10)
    c.drawString(
        MARGEM_X + (LARGURA_UTIL - largura_texto) / 2,
        banda_y + (banda_altura - 10) / 2 + 2,
        TEXTO_AGRADECIMENTO,
    )
    c.setFillColorRGB(0, 0, 0)


def gerar_pdf_orcamento(orcamento, itens):
    """orcamento: sqlite3.Row da tabela orcamentos. itens: lista de sqlite3.Row da tabela itens.

    Devolve os bytes do PDF pronto.
    """
    _registrar_fontes()

    import io

    buffer = io.BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    c.setTitle(f"Orçamento - {orcamento['cliente_nome']}")

    total_centavos = sum(item["quantidade"] * item["preco_centavos"] for item in itens)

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
            y = _desenhar_linha(c, y, linha.altura, linha.linhas_descricao, linha.valor, modo)

        if e_ultima:
            y = _desenhar_linha(
                c,
                y,
                modo["linha"],
                [""],
                centavos_para_reais(total_centavos),
                modo,
                negrito=True,
                rotulo="TOTAL",
            )

            _desenhar_garantia_e_rodape(c, y, orcamento)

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
