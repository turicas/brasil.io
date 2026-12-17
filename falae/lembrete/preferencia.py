from datetime import time

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from falae.acesso import esta_convidado, privada, vinculado
from falae.formulario import ErrosNosCampos
from falae.models import PreferenciaLembrete, VinculoTelegram
from falae.models.lembrete import BRASILIA

from .fuso import fusos_disponiveis

DIAS = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo")
PERIODOS = {
    "manha": ("Manhã", time(0), time(11, 59), time(9)),
    "tarde": ("Tarde", time(12), time(17, 59), time(15)),
    "noite": ("Noite", time(18), time(23, 59), time(20)),
}


def ativar(vinculo: VinculoTelegram, fuso: str) -> None:
    """A confirmação inicial define a agenda. Novo vínculo não desfaz uma pausa."""
    PreferenciaLembrete.objects.get_or_create(
        participante_id=vinculo.participante_id,
        defaults={"fuso_horario": fuso if fuso in fusos_disponiveis() else BRASILIA},
    )


def pausar(vinculo: VinculoTelegram) -> None:
    PreferenciaLembrete.objects.filter(participante_id=vinculo.participante_id, ativa=True).update(
        ativa=False, alterada_em=timezone.now()
    )


class Agenda(ErrosNosCampos, forms.Form):
    ativa = forms.BooleanField(label="Receber lembretes pelo Telegram", required=False)
    dias_semana = forms.TypedMultipleChoiceField(
        choices=list(enumerate(DIAS, 1)), coerce=int, required=False, widget=forms.CheckboxSelectMultiple
    )
    fuso_horario = forms.ChoiceField(
        label="Fuso horário",
        widget=forms.Select(attrs={"class": "browser-default"}),
    )

    def __init__(self, preferencia: PreferenciaLembrete, *args):
        self.preferencia = preferencia
        super().__init__(
            *args,
            initial={
                "ativa": preferencia.ativa,
                "dias_semana": preferencia.dias_semana,
                "fuso_horario": preferencia.fuso_horario,
            },
        )
        self.fields["fuso_horario"].choices = [(nome, nome) for nome in fusos_disponiveis()]
        self.periodos = []
        for nome, (titulo, inicio, fim, sugestao) in PERIODOS.items():
            horario = getattr(preferencia, nome)
            marcar = f"usar_{nome}"
            self.fields[marcar] = forms.BooleanField(label=titulo, required=False, initial=horario is not None)
            minimo, maximo = inicio.strftime("%H:%M"), fim.strftime("%H:%M")
            self.fields[nome] = forms.TimeField(
                label=f"Horário da {titulo.lower()}",
                required=False,
                initial=horario or sugestao,
                widget=forms.TimeInput(format="%H:%M", attrs={"type": "time", "min": minimo, "max": maximo}),
                input_formats=["%H:%M"],
            )
            self.periodos.append((self[marcar], self[nome], minimo, maximo))

    def clean(self):
        dados = super().clean()
        if not dados.get("ativa"):
            return dados
        if not dados.get("dias_semana") and "dias_semana" not in self.errors:
            self.add_error("dias_semana", "Escolha pelo menos um dia da semana.")
        if not any(dados.get(f"usar_{nome}") for nome in PERIODOS):
            for marcar, *_ in self.periodos:
                marcar.field.widget.attrs.update({"aria-invalid": "true", "aria-describedby": "periodos_erro"})
            raise forms.ValidationError("Escolha pelo menos um período do dia.")
        for nome, (_, inicio, fim, _) in PERIODOS.items():
            if not dados.get(f"usar_{nome}"):
                dados[nome] = None
            elif nome not in self.errors and not (dados.get(nome) and inicio <= dados[nome] <= fim):
                self.add_error(nome, f"Informe um horário entre {inicio:%H:%M} e {fim:%H:%M}.")
        return dados

    def salvar(self) -> None:
        dados = self.cleaned_data
        agenda = self.preferencia
        agenda.ativa = dados["ativa"]
        if agenda.ativa:
            agenda.dias_semana = sorted(set(dados["dias_semana"]))
            agenda.fuso_horario = dados["fuso_horario"]
            for nome in PERIODOS:
                setattr(agenda, nome, dados[nome])
        agenda.save()


@privada
@login_required
@vinculado
@require_http_methods(["GET", "POST"])
def preferencias(request):
    participante = request.user.participante_falae
    if request.method == "POST":
        with transaction.atomic():
            agenda = PreferenciaLembrete.objects.select_for_update().filter(participante=participante).first()
            if not agenda or not esta_convidado(request.user):
                return redirect("falae:inicio")
            form = Agenda(agenda, request.POST)
            if "desativar" in request.POST:
                pausar(participante.vinculo)
                messages.success(request, "Lembretes desativados. Guardamos seus dias e horários.")
                return redirect("falae:inicio")
            if form.is_valid():
                if (
                    form.cleaned_data["ativa"]
                    and VinculoTelegram.objects.filter(participante=participante, bloqueado=True).exists()
                ):
                    form.add_error(
                        "ativa", "Desbloqueie o robô no Telegram e envie /start antes de reativar os lembretes."
                    )
                else:
                    form.salvar()
                    messages.success(request, "Lembretes atualizados." if agenda.ativa else "Lembretes desativados.")
                    return redirect("falae:inicio")
    else:
        agenda = participante.preferencia
        form = Agenda(agenda)
    return render(
        request,
        "falae/lembretes.html",
        {"form": form, "ativa": agenda.ativa, "bloqueado": participante.vinculo.bloqueado},
    )
