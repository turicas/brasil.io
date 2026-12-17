from django.db import models
from django.utils import timezone


class VinculoTelegram(models.Model):
    id_usuario_telegram = models.BigIntegerField(
        "ID no Telegram", unique=True, null=False, help_text="Identificador numérico da conta que confirmou o vínculo."
    )
    id_conversa_telegram = models.BigIntegerField(
        "ID da conversa",
        unique=True,
        null=False,
        help_text="Conversa privada usada pelo robô para falar com o participante.",
    )
    criado_em = models.DateTimeField(
        "Criado em", default=timezone.now, null=False, help_text="Quando a pessoa confirmou o código no Brasil.IO."
    )
    participante = models.OneToOneField(
        "falae.Participante",
        verbose_name="Participante",
        related_name="vinculo",
        on_delete=models.PROTECT,
        null=False,
        help_text="Titular da conta do Brasil.IO vinculada ao Telegram.",
    )
    id = models.AutoField("ID", primary_key=True, null=False)
    bloqueado = models.BooleanField(
        "Robô bloqueado",
        default=False,
        null=False,
        help_text="O robô não recebe contribuições nem envia lembretes enquanto o vínculo estiver bloqueado.",
    )

    class Meta:
        verbose_name = "Vínculo"
        verbose_name_plural = "Vínculos"
        ordering = ["criado_em", "pk"]

    def __str__(self):
        return f"Vínculo do participante {self.participante_id}"


class SolicitacaoVinculo(models.Model):
    criada_em = models.DateTimeField(
        "Criada em",
        default=timezone.now,
        null=False,
        help_text="Quando o participante gerou o link de vinculação no painel.",
    )
    expira_em = models.DateTimeField(
        "Expira em", null=False, help_text="Prazo de dez minutos para abrir o link e confirmar o código no painel."
    )
    usada_em = models.DateTimeField(
        "Usada em", null=True, help_text="Quando a primeira conta do Telegram apresentou a chave ao robô."
    )
    concluida_em = models.DateTimeField(
        "Concluída em", null=True, help_text="Quando o código foi confirmado e o vínculo foi criado."
    )
    invalidada_em = models.DateTimeField(
        "Invalidada em", null=True, help_text="Quando a solicitação foi encerrada sem criar um vínculo."
    )
    id_usuario_telegram = models.BigIntegerField(
        "ID no Telegram",
        null=True,
        help_text="Conta que abriu o link e passou a ser a única que pode concluir esta solicitação.",
    )
    id_conversa_telegram = models.BigIntegerField(
        "ID da conversa", null=True, help_text="Conversa privada em que o robô deve enviar o código."
    )
    participante = models.ForeignKey(
        "falae.Participante",
        verbose_name="Participante",
        on_delete=models.PROTECT,
        null=False,
        help_text="Conta do Brasil.IO que iniciou a vinculação.",
    )
    id = models.AutoField("ID", primary_key=True, null=False)
    tentativas_incorretas = models.PositiveSmallIntegerField(
        "Códigos incorretos", default=0, null=False, help_text="A quinta tentativa incorreta invalida a solicitação."
    )
    hmac_token = models.CharField(
        "Identificador da solicitação",
        max_length=64,
        unique=True,
        null=False,
        help_text="HMAC da chave de vinculação usado para localizar o pedido ao receber o comando /start.",
    )
    token_cifrado = models.TextField(
        "Chave de vinculação cifrada",
        blank=True,
        null=False,
        help_text="Permite reapresentar o mesmo link e QR Code enquanto a chave ainda não foi usada.",
    )
    hmac_codigo = models.CharField(
        "Verificador do código",
        max_length=64,
        blank=True,
        null=False,
        help_text="HMAC do código de seis dígitos, específico desta solicitação.",
    )

    class Meta:
        verbose_name = "Solicitação de vínculo"
        verbose_name_plural = "Solicitações de vínculo"
        ordering = ["-criada_em", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["participante"],
                condition=models.Q(invalidada_em=None, concluida_em=None),
                name="falae_uma_solicitacao_aberta",
            ),
            models.CheckConstraint(check=models.Q(tentativas_incorretas__lte=5), name="falae_maximo_cinco_tentativas"),
        ]

    def vigente(self):
        return not self.invalidada_em and not self.concluida_em and self.expira_em > timezone.now()

    def __str__(self):
        return f"Solicitação {self.pk} do participante {self.participante_id}"


class ConversaTelegram(models.Model):
    id_usuario_telegram = models.BigIntegerField(
        "ID no Telegram",
        unique=True,
        null=False,
        help_text="Identifica a pessoa mesmo antes de vincular a conta ao Brasil.IO.",
    )
    id_conversa_telegram = models.BigIntegerField(
        "ID da conversa", unique=True, null=False, help_text="Identificador da conversa privada com o robô."
    )
    aviso_em = models.DateTimeField(
        "Aviso de privacidade enviado em",
        null=True,
        help_text="Quando o Telegram confirmou o envio do aviso de privacidade.",
    )
    bloqueada_em = models.DateTimeField(
        "Bloqueada em",
        null=True,
        help_text="Quando o robô identificou o bloqueio mais recente, mesmo que a conversa tenha sido retomada.",
    )
    estado_em = models.DateTimeField(
        "Última mudança no Telegram",
        null=True,
        help_text="Horário do último evento de bloqueio ou retomada considerado pelo robô.",
    )
    estado_update_id = models.BigIntegerField(
        "ID da mudança no Telegram",
        null=True,
        help_text="Desempata eventos de bloqueio e retomada ocorridos no mesmo segundo.",
    )
    id = models.AutoField("ID", primary_key=True, null=False)
    expurgo_pendente = models.BooleanField(
        "Exclusão integral pendente",
        default=False,
        null=False,
        help_text="Suspende o processamento das mensagens até concluir a exclusão dos dados da conversa.",
    )
    bloqueado = models.BooleanField(
        "Robô bloqueado",
        default=False,
        null=False,
        help_text="Indica se o robô está impedido de enviar mensagens nesta conversa.",
    )

    class Meta:
        verbose_name = "Conversa"
        verbose_name_plural = "Conversas"
        ordering = ["id_usuario_telegram"]

    def __str__(self):
        return f"Conversa {self.pk}"


class Resultado(models.IntegerChoices):
    PENDENTE = 1, "Aguardando fila"
    FILA = 2, "Enfileirado"
    PROCESSANDO = 3, "Processando"
    PROCESSADO = 4, "Processado"
    ENVIANDO = 5, "Enviando"
    ENVIADO = 6, "Entrega confirmada"
    INCERTO = 7, "Entrega incerta"
    AUSENTE = 8, "Original ausente"
    BLOQUEADO = 9, "Robô bloqueado"
    SUPRIMIDO = 10, "Resposta suprimida"
    FALHA = 11, "Falha definitiva"
    REPETIR = 12, "Falha temporária"
    PREVIA = 13, "Prévia de homologação"
    RECUPERAVEL = 14, "Aguardando reprocessamento manual"


class Direcao(models.IntegerChoices):
    ENTRADA = 1, "Pessoa -> robô"
    SAIDA = 2, "Robô -> pessoa"


class Tipo(models.IntegerChoices):
    INICIO = 1, "Início"
    VINCULAR = 2, "Vincular conta"
    AJUDA = 3, "Ajuda"
    TEXTO = 4, "Texto"
    ENCAMINHADA = 5, "Mensagem encaminhada"
    BLOQUEIO = 6, "Bloqueio"
    PEDIR_IDEIA = 7, "Pedido de ideia"
    VOZ = 8, "Mensagem de voz"
    AUDIO = 9, "Áudio"
    DOCUMENTO = 10, "Documento"
    VIDEO = 11, "Vídeo"
    MENSAGEM_VIDEO = 12, "Mensagem de vídeo"
    ANIMACAO = 13, "Animação"
    FOTO = 14, "Foto"
    FIGURINHA = 15, "Figurinha"
    LOCALIZACAO = 16, "Localização"
    LOCAL = 17, "Local"
    CONTATO = 18, "Contato"
    ENQUETE = 19, "Enquete"
    STORY = 20, "Story"
    MIDIA_PAGA = 21, "Mídia paga"
    OUTRO = 22, "Outro"
    ORIENTACAO = 23, "Orientação"
    CODIGO = 24, "Código de vínculo"
    PAUSA = 25, "Pausa"
    INSTRUCOES = 26, "Instruções"
    APRESENTACAO = 27, "Apresentação"
    FALHA_AUDIO = 28, "Falha no processamento do áudio"
    CONFIRMACAO = 29, "Confirmação"
    SUGESTAO = 30, "Sugestão"
    BOAS_VINDAS = 31, "Boas-vindas"
    LEMBRETE = 32, "Lembrete"


class EventoTelegram(models.Model):
    Resultado = Resultado
    Direcao = Direcao
    Tipo = Tipo

    id_usuario_telegram = models.BigIntegerField(
        "ID no Telegram", null=True, help_text="Identificador da pessoa, quando informado pelo Telegram."
    )
    id_conversa_telegram = models.BigIntegerField(
        "ID da conversa", null=True, help_text="Identifica a conversa, o grupo ou o canal, quando disponível."
    )
    id_mensagem_telegram = models.BigIntegerField(
        "ID da mensagem", null=True, help_text="Identifica a mensagem dentro da conversa no Telegram."
    )
    id_atualizacao_telegram = models.BigIntegerField(
        "ID da atualização",
        null=True,
        help_text="Identificador usado para não processar duas vezes a mesma entrega do Telegram.",
    )
    id_mensagem_respondida = models.BigIntegerField(
        "Em resposta à mensagem",
        null=True,
        help_text="ID da mensagem citada com a opção Responder. Pode ser diferente do último lembrete.",
    )
    enviado_em = models.DateTimeField(
        "Enviado em",
        null=True,
        help_text="Horário de envio da mensagem. Para um clique em botão, vale o recebimento do evento.",
    )
    recebido_em = models.DateTimeField(
        "Registrado em",
        default=timezone.now,
        null=False,
        help_text="Quando o Brasil.IO registrou a entrada ou preparou a saída.",
    )
    alterado_em = models.DateTimeField(
        "Última tentativa",
        default=timezone.now,
        null=False,
        help_text="Horário local de atualização do processamento ou do envio.",
    )
    proxima_tentativa_em = models.DateTimeField(
        "Próxima tentativa",
        null=True,
        help_text="Quando a fila poderá retomar o processamento ou o envio após uma falha temporária.",
    )
    evento_origem = models.ForeignKey(
        "self",
        verbose_name="Evento de origem",
        null=True,
        related_name="respostas",
        on_delete=models.CASCADE,
        help_text="Entrada que motivou esta resposta do robô, quando houver.",
    )
    solicitacao_vinculo = models.ForeignKey(
        SolicitacaoVinculo,
        verbose_name="Solicitação de vínculo",
        null=True,
        on_delete=models.SET_NULL,
        help_text="Pedido associado ao comando de vinculação ou ao envio do código.",
    )
    id = models.AutoField("ID", primary_key=True, null=False)
    tentativas = models.PositiveSmallIntegerField(
        "Tentativas",
        default=0,
        null=False,
        help_text="Quantidade de vezes que a aplicação iniciou o processamento ou o envio.",
    )
    direcao = models.PositiveSmallIntegerField(
        "Direção",
        choices=Direcao.choices,
        default=Direcao.ENTRADA,
        null=False,
        help_text="Indica se a mensagem veio da pessoa ou foi enviada pelo robô.",
    )
    tipo = models.PositiveSmallIntegerField(
        "Tipo",
        choices=Tipo.choices,
        null=False,
        help_text="Ação registrada, como mensagem de voz, pedido de ideia ou confirmação de vínculo.",
    )
    resultado = models.PositiveSmallIntegerField(
        "Resultado",
        choices=Resultado.choices,
        default=Resultado.PENDENTE,
        null=False,
        help_text="Situação do processamento. Uma entrega incerta não equivale a uma confirmação.",
    )
    edicao = models.BooleanField(
        "Edição",
        default=False,
        null=False,
        help_text="Indica uma alteração no Telegram. Comandos editados não são executados novamente.",
    )
    eh_orientacao = models.BooleanField(
        "Orientação",
        default=False,
        null=False,
        help_text="Por pessoa, a cada 60 minutos: até dez avisos sobre mensagens de voz e três orientações gerais.",
    )
    inclui_aviso_privacidade = models.BooleanField(
        "Aviso de privacidade",
        default=False,
        null=False,
        help_text="Indica se a resposta inclui o aviso sobre o registro da conversa.",
    )
    robo = models.CharField(
        "Robô",
        max_length=64,
        blank=True,
        null=False,
        help_text="Identificador do robô que recebeu ou enviou a mensagem.",
    )
    chave_idempotencia = models.CharField(
        "Chave de envio",
        max_length=200,
        null=True,
        unique=True,
        help_text="Identifica a resposta ou o lembrete para evitar envios duplicados.",
    )
    motivo = models.CharField(
        "Motivo",
        max_length=250,
        blank=True,
        null=False,
        help_text="Justificativa para uma recusa, uma falha ou uma mensagem não enviada.",
    )
    dados = models.JSONField(
        "Dados do evento",
        default=dict,
        blank=True,
        null=False,
        help_text="Conteúdo e metadados da interação após a filtragem de informações sensíveis.",
    )
    id_arquivo_cifrado = models.TextField(
        "Referência cifrada do áudio",
        blank=True,
        null=False,
        help_text="Identificador temporário usado para baixar a mensagem de voz do Telegram.",
    )
    conteudo_temporario_cifrado = models.TextField(
        "Conteúdo temporário cifrado",
        blank=True,
        null=False,
        help_text="Dados necessários para responder a um botão ou enviar uma mensagem pendente.",
    )

    class Meta:
        verbose_name = "Evento da conversa"
        verbose_name_plural = "Histórico de conversas"
        constraints = [
            models.CheckConstraint(
                check=models.Q(resultado__in=Resultado.values), name="falae_eventotelegram_resultado"
            ),
            models.CheckConstraint(check=models.Q(direcao__in=Direcao.values), name="falae_eventotelegram_direcao"),
            models.CheckConstraint(check=models.Q(tipo__in=Tipo.values), name="falae_eventotelegram_tipo"),
            models.UniqueConstraint(fields=["robo", "id_atualizacao_telegram"], name="falae_eventotelegram_por_robo"),
        ]
        ordering = ["recebido_em", "pk"]
        indexes = [
            models.Index(fields=["id_usuario_telegram", "enviado_em"]),
            models.Index(fields=["recebido_em", "id"]),
            models.Index(fields=["id_conversa_telegram", "id"]),
            models.Index(fields=["resultado", "proxima_tentativa_em"]),
            models.Index(
                fields=["id"],
                condition=~models.Q(id_arquivo_cifrado="", conteudo_temporario_cifrado=""),
                name="falae_evento_transitorio",
            ),
        ]

    def __str__(self):
        return f"{self.get_direcao_display()}: {self.get_tipo_display()} ({self.pk})"
