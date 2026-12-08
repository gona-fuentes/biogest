import re

from django import forms
from django.contrib.auth import get_user_model
from .models import Laboratorio

User = get_user_model()


class PerfilPatologoForm(forms.ModelForm):
    """ Formulario para que el patólogo actualice sus datos y firma digital """
    # El PIN no es un campo del modelo en el formulario: se recibe en claro y se guarda solo su hash.
    pin_firma = forms.CharField(
        required=False,
        label='PIN de Seguridad',
        help_text='Déjelo en blanco para mantener el PIN actual.',
        widget=forms.PasswordInput(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm', 'placeholder': '****', 'maxlength': '6', 'autocomplete': 'new-password'}),
    )

    class Meta:
        model = User
        fields = ['first_name', 'last_name', 'email', 'registro_medico', 'firma']
        labels = {
            'first_name': 'Nombre',
            'last_name': 'Apellido',
            'email': 'Correo Electrónico',
            'registro_medico': 'N° Registro Médico (RNS)',
            'firma': 'Firma Digitalizada (Imagen PNG)',
        }
        widgets = {
            'first_name': forms.TextInput(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm'}),
            'last_name': forms.TextInput(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm'}),
            'email': forms.EmailInput(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm'}),
            'registro_medico': forms.TextInput(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm', 'placeholder': 'Ej: 123456-MINSAL'}),
        }

    def clean_pin_firma(self):
        pin = self.cleaned_data.get('pin_firma', '').strip()
        if pin and not re.fullmatch(r'\d{4,6}', pin):
            raise forms.ValidationError('El PIN debe tener entre 4 y 6 dígitos.')
        return pin

    def save(self, commit=True):
        usuario = super().save(commit=False)
        pin = self.cleaned_data.get('pin_firma')
        if pin:
            usuario.establecer_pin(pin)
        if commit:
            usuario.save()
        return usuario


class CrearUsuarioAdminForm(forms.ModelForm):
    """ Formulario administrativo para la creación rápida de usuarios con roles """
    rol = forms.ChoiceField(
        choices=[('Laboratorio', 'Clínico / Laboratorio'), ('Patólogo', 'Patólogo')],
        label="Rol del Usuario",
        widget=forms.Select(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm'})
    )
    password = forms.CharField(
        label="Contraseña",
        widget=forms.PasswordInput(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm'})
    )

    class Meta:
        model = User
        fields = ['username', 'first_name', 'last_name', 'email', 'laboratorio', 'password']
        labels = {
            'username': 'Nombre de Usuario',
            'first_name': 'Nombre',
            'last_name': 'Apellido',
            'email': 'Correo Electrónico',
            'laboratorio': 'Laboratorio Asignado',
        }
        widgets = {
            'username': forms.TextInput(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm'}),
            'first_name': forms.TextInput(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm'}),
            'last_name': forms.TextInput(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm'}),
            'email': forms.EmailInput(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm'}),
            'laboratorio': forms.Select(attrs={'class': 'w-full px-3 py-2 border border-gray-300 rounded focus:ring-clinica focus:outline-none text-sm'}),
        }