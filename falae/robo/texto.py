from falae import robo


def privacidade() -> str:
    return (
        "Desde o primeiro contato, registramos seu ID, suas mensagens e seu perfil do Telegram, "
        "além dos horários e resultados das interações, para acompanhar o uso do robô e prestar suporte. "
        "Isso não inscreve você no piloto. "
        "Mantemos os registros enquanto forem necessários. Para excluir, escreva a contato@brasil.io (assunto: Falaê). "
        f'Saiba mais: {robo.endereco("privacidade")}'
    )


def instrucoes() -> str:
    return "Que bom ter você no Falaê! " + ajuda()


def ajuda() -> str:
    return (
        "Grave uma mensagem de voz aqui pelo microfone do Telegram, de 30 segundos a 3 minutos. "
        "Não encaminhe mensagens nem anexe arquivos. Fale naturalmente sobre seu dia ou uma comida de que gosta. "
        "Não conte informações sensíveis suas ou de outras pessoas.\n"
        "/start - Iniciar ou rever as instruções\n/ajuda - Consultar as regras\n"
        f'Para participar, acompanhar ou excluir seus áudios, acesse {robo.endereco("inicio")}\n'
        f'Alterar horários ou desativar lembretes no Brasil.IO: {robo.endereco("lembretes")}'
    )


def introducao() -> str:
    return (
        "No Falaê, reunimos gravações de fala espontânea em Português. "
        f'Para vincular sua conta ou conferir se seu nome está na lista de convidados, acesse {robo.endereco("inicio")}'
    )


def orientar(motivo: str) -> str:
    return (
        f"{motivo} Entendo /start, /ajuda e mensagens de voz. "
        "Use o microfone do Telegram e grave de 30 segundos a 3 minutos, sem encaminhar mensagens."
    )


PEDIR_IDEIA = "falae:ideia"


def botao_ideia() -> dict:
    return {"inline_keyboard": [[{"text": "Me dê uma ideia de assunto", "callback_data": PEDIR_IDEIA}]]}
