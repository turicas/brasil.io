from django import forms

from falae.catalogo import UF
from falae.models import Perfil


class OpcaoExplicita(forms.CheckboxInput):
    def value_from_datadict(self, data, files, name):
        return str(data.get(name, "")).lower() in {"on", "1", "true"}


class Maioridade(forms.Form):
    maioridade = forms.BooleanField(
        widget=OpcaoExplicita,
        label="Declaro que já completei 18 anos.",
        error_messages={"required": "Para participar, você precisa ter 18 anos completos."},
    )


class Confirmacao(forms.Form):
    condicoes = forms.IntegerField(widget=forms.HiddenInput)
    aceito = forms.BooleanField(
        widget=OpcaoExplicita,
        label="Li e aceito participar do Falaê nas condições acima.",
        error_messages={"required": "Para participar, confirme o aceite dos combinados."},
    )


class ErrosNosCampos:
    def add_error(self, field, error):
        super().add_error(field, error)
        for nome in self.errors.keys() & self.fields.keys():
            self.fields[nome].widget.attrs.update(
                {"aria-invalid": "true", "aria-describedby": f"{self[nome].auto_id}_erro"}
            )


class PerfilDeFala(ErrosNosCampos, forms.ModelForm):
    ano_nascimento = forms.RegexField(
        label="Ano de nascimento",
        regex=r"^[0-9]{4}\Z",
        error_messages={"invalid": "Use quatro algarismos, por exemplo, 1990."},
        widget=forms.TextInput(attrs={"inputmode": "numeric", "maxlength": 4, "pattern": "[0-9]{4}"}),
    )

    class Meta:
        model = Perfil
        fields = Perfil.CAMPOS
        widgets = {campo: forms.Select(attrs={"class": "browser-default"}) for campo in ("pais", "uf", "sexo")}
        labels = {"uf": "Estado (UF)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["pais"].initial = "BR"
        self.fields["sexo"].choices = [("", "Selecione"), *Perfil.Sexo.choices]
        brasil = self["pais"].value() == "BR"
        self.fields["uf"].choices = [("", "Selecione o estado" if brasil else "Fora do Brasil"), *UF.choices]
        if not brasil:
            self.fields["municipio"].label = "Cidade ou localidade"

    def clean_ano_nascimento(self) -> int:
        return int(self.cleaned_data["ano_nascimento"])
