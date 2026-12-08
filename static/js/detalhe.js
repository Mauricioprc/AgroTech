(function () {
    "use strict";

    function inicializarExclusao() {
        var modal = document.getElementById("modal-excluir");
        var botaoAbrir = document.getElementById("botao-excluir");
        var botaoCancelar = document.getElementById("botao-cancelar-exclusao");
        if (!botaoAbrir) {
            return;
        }

        botaoAbrir.addEventListener("click", function () {
            modal.hidden = false;
        });
        botaoCancelar.addEventListener("click", function () {
            modal.hidden = true;
        });
    }

    function suportaCompartilharArquivo() {
        if (typeof navigator.canShare !== "function") {
            return false;
        }
        try {
            var arquivoTeste = new File(["x"], "teste.pdf", { type: "application/pdf" });
            return navigator.canShare({ files: [arquivoTeste] });
        } catch (erro) {
            return false;
        }
    }

    // Número completo (DDD + local) vira link direto pro chat do cliente;
    // sem DDD (telefone fixo local, sem como adivinhar o DDD certo) ou sem
    // telefone cadastrado, abre o WhatsApp deixando o usuário escolher a
    // conversa.
    function telefoneParaWhatsapp(telefone) {
        var digitos = (telefone || "").replace(/\D/g, "");
        return digitos.length === 10 || digitos.length === 11 ? digitos : null;
    }

    function linkWhatsapp(telefoneDigitos) {
        var texto = "Olá! Segue o orçamento em anexo.";
        var base = telefoneDigitos ? "https://wa.me/55" + telefoneDigitos : "https://wa.me/";
        return base + "?text=" + encodeURIComponent(texto);
    }

    function inicializarWhatsapp() {
        var botao = document.getElementById("botao-whatsapp");
        if (!botao) {
            return;
        }

        var urlPdf = botao.dataset.urlPdf;
        var urlMarcarEnviado = botao.dataset.urlMarcarEnviado;
        var csrfToken = botao.dataset.csrf;
        var nomeArquivo = botao.dataset.nomeArquivo;
        var telefone = botao.dataset.telefone;
        var status = document.getElementById("whatsapp-status");

        function mostrarStatus(texto, erro) {
            status.textContent = texto;
            status.hidden = false;
            status.classList.toggle("texto-status-erro", !!erro);
        }

        function baixarArquivo(blob, nome) {
            var url = URL.createObjectURL(blob);
            var link = document.createElement("a");
            link.href = url;
            link.download = nome;
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            window.setTimeout(function () {
                URL.revokeObjectURL(url);
            }, 1000);
        }

        function marcarComoEnviado() {
            return fetch(urlMarcarEnviado, {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded" },
                body: "csrf_token=" + encodeURIComponent(csrfToken)
            }).then(function (resposta) {
                if (!resposta.ok) {
                    throw new Error("Falha ao registrar o envio.");
                }
                return resposta.json();
            });
        }

        function enviarCompartilhandoArquivo() {
            mostrarStatus("Preparando o PDF...");
            fetch(urlPdf)
                .then(function (resposta) {
                    if (!resposta.ok) {
                        throw new Error("Falha ao gerar o PDF.");
                    }
                    return resposta.blob();
                })
                .then(function (blob) {
                    var arquivo = new File([blob], nomeArquivo, { type: "application/pdf" });
                    status.hidden = true;
                    return navigator
                        .share({ files: [arquivo] })
                        .then(marcarComoEnviado)
                        .then(function (dados) {
                            mostrarStatus("Enviado em " + dados.enviado_em_formatado + ".");
                            window.setTimeout(function () {
                                window.location.reload();
                            }, 900);
                        })
                        .catch(function (erro) {
                            if (erro && erro.name === "AbortError") {
                                status.hidden = true;
                                return;
                            }
                            mostrarStatus("Não deu para compartilhar. Tente de novo.", true);
                        });
                })
                .catch(function () {
                    mostrarStatus("Não deu para gerar o PDF agora. Tente de novo.", true);
                })
                .finally(function () {
                    botao.disabled = false;
                });
        }

        function enviarAbrindoWhatsappEBaixandoPdf() {
            // Abre já, no clique: um window.open() feito depois de um fetch
            // assíncrono costuma ser bloqueado como pop-up pelo navegador.
            window.open(linkWhatsapp(telefoneParaWhatsapp(telefone)), "_blank");
            mostrarStatus("Preparando o PDF...");

            fetch(urlPdf)
                .then(function (resposta) {
                    if (!resposta.ok) {
                        throw new Error("Falha ao gerar o PDF.");
                    }
                    return resposta.blob();
                })
                .then(function (blob) {
                    baixarArquivo(blob, nomeArquivo);
                    return marcarComoEnviado();
                })
                .then(function (dados) {
                    mostrarStatus(
                        "PDF baixado (" +
                            dados.enviado_em_formatado +
                            "). Anexe o arquivo baixado na conversa que abriu no WhatsApp."
                    );
                })
                .catch(function () {
                    mostrarStatus("Não deu para gerar o PDF agora. Tente de novo.", true);
                })
                .finally(function () {
                    botao.disabled = false;
                });
        }

        botao.addEventListener("click", function () {
            botao.disabled = true;
            if (suportaCompartilharArquivo()) {
                enviarCompartilhandoArquivo();
            } else {
                enviarAbrindoWhatsappEBaixandoPdf();
            }
        });
    }

    document.addEventListener("DOMContentLoaded", function () {
        inicializarExclusao();
        inicializarWhatsapp();
    });
})();
